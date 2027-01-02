"""Source-layout, registration and documentation contract of the `search_nlp` read tool.

Tools are module-level defs, so a def in the wrong gate block or after the entrypoint is silently
absent (MCP CLAUDE.md Rule 4); the docstring is the only place an agent learns the size ceiling and
that a `gte` total is a lower bound (Rule 8).
"""

import re
from pathlib import Path

import pytest

from vams_mcp import server

SERVER_PATH = Path(server.__file__)
SOURCE_TEXT = SERVER_PATH.read_text(encoding="utf-8")
README_TEXT = (SERVER_PATH.parents[1] / "README.md").read_text(encoding="utf-8")
CLAUDE_TEXT = (SERVER_PATH.parents[1] / "CLAUDE.md").read_text(encoding="utf-8")
REPO_ROOT = SERVER_PATH.parents[3]

WARNING_CODES = ("truncated:window", "truncated:targets", "databases:none_accessible",
                 "opensearch:fields_ignored", "opensearch:enrichment_failed", "segments:window_full")


def _line_of(text: str) -> int:
    for number, line in enumerate(SOURCE_TEXT.splitlines(), start=1):
        if line == text:
            return number
    raise AssertionError(f"line not found in server.py: {text!r}")


def _def_line_of(name: str) -> int:
    match = re.search(rf"^[ \t]*def {re.escape(name)}\(", SOURCE_TEXT, re.M)
    assert match, f"no def {name}( in server.py"
    return SOURCE_TEXT.count("\n", 0, match.start()) + 1


def _docstring_of(name: str) -> str:
    match = re.search(
        rf'^[ \t]*def {re.escape(name)}\(.*?\)\s*->[^:]*:\s*"""(.*?)"""', SOURCE_TEXT, re.S | re.M
    )
    assert match, f"def {name}( has no docstring"
    return match.group(1)


def _function_source(name: str) -> str:
    """The body of a module-level def, up to the next module-level statement (a decorator, def or
    assignment — the signature's own closing paren also sits in column 0 and must not end it)."""
    match = re.search(rf"^def {re.escape(name)}\(.*?(?=^(?:@|def |\w))", SOURCE_TEXT, re.S | re.M)
    assert match, f"no def {name}( in server.py"
    return match.group(0)


@pytest.mark.asyncio
async def test_search_nlp_is_registered_with_both_gates_off():
    tools = {t.name: t for t in await server.mcp.list_tools()}
    assert "search_nlp" in tools
    schema = getattr(tools["search_nlp"], "input_schema", None) or getattr(tools["search_nlp"], "inputSchema")
    assert schema["required"] == ["query"]
    assert set(schema["properties"]) == {"query", "database_ids", "entity_type", "size",
                                         "include_archived", "file_classes", "file_extensions",
                                         "metadata_query", "geo_search", "tags", "include_segments", "enrich",
                                         "favorites_only", "include_metrics", "downloads_min",
                                         "downloads_max", "last_upload_from", "last_upload_to"}


def test_search_nlp_forwards_every_field_of_the_route_model():
    """MCP CLAUDE.md Rule 9: the route's narrowing fields, read from the backend model, must all be
    reachable — `enrich` is forwarded as the opt-out `enrich=False`; `filters` because raw OpenSearch clauses are not a tool-level knob."""
    model_source = (REPO_ROOT / "backend/backend/models/vectorsearch.py").read_text(encoding="utf-8")
    model = re.search(r"class NlpSearchRequestModel\(BaseModel\):\n(.*?)\n\n    class Config",
                      model_source, re.S)
    assert model, "NlpSearchRequestModel not found in the backend model module"
    route_fields = set(re.findall(r"^    (\w+): ", model.group(1), re.M))
    assert route_fields >= {"query", "entityTypes", "databaseIds", "includeArchived", "includeSegments",
                            "fileClasses", "fileExtensions", "size", "metadataQuery",
                            "metadataSearchMode", "geoSearch", "tags"}, route_fields
    not_tool_knobs = {"filters", "metadataSearchMode"}  # mode is fixed to "both" beside metadataQuery
    forwarded = set(re.findall(r'request\["(\w+)"\] = ', _function_source("_build_nlp_search_request")))
    forwarded |= {"query", "entityTypes", "size", "includeArchived"}  # the literal dict
    assert route_fields - not_tool_knobs <= forwarded, route_fields - not_tool_knobs - forwarded


def test_search_nlp_file_class_ids_match_the_backend_classifier():
    """The tool validates `file_classes` against a copy of the backend's FILE_CLASSES before the call
    (the route refuses an unknown id too); the copy must not drift from the source."""
    backend_source = (REPO_ROOT / "backend/backend/common/vectorsearch/fileClassIntent.py").read_text(
        encoding="utf-8")
    phrases = re.search(r"FILE_CLASS_PHRASES: Dict\[str, str\] = \{(.*?)\n\}", backend_source, re.S)
    assert phrases, "FILE_CLASS_PHRASES not found in the backend classifier module"
    backend_ids = re.findall(r'^\s+"([a-z0-9]+)":', phrases.group(1), re.M)
    assert len(backend_ids) == 15
    assert list(server._NLP_FILE_CLASSES) == backend_ids
    doc = " ".join(_docstring_of("search_nlp").split())  # the list wraps across docstring lines
    assert ", ".join(backend_ids) in doc, "the docstring must list the exact ids an agent may pass"
    assert "3d-model" not in doc


def test_search_nlp_sits_in_the_read_section_beside_the_keyword_search_tools():
    assert _def_line_of("search_files") < _def_line_of("search_nlp") < _def_line_of("get_search_fields")
    assert _def_line_of("search_nlp") < _line_of("if CONFIG.enable_writes:")
    assert SOURCE_TEXT.count("\ndef search_nlp(") == 1


def test_search_nlp_docstring_states_the_bounds_and_the_closed_warning_set():
    doc = _docstring_of("search_nlp")
    assert "1..100" in doc and "1..1000" in doc and "100 ids" in doc
    assert "gte" in doc and "lower bound" in doc.lower()
    # The docstring says why every non-zero total is a minimum, not only when a window fills.
    flat = " ".join(doc.split())
    assert "Every `total` that is not zero is a LOWER BOUND" in flat
    assert "approximate nearest-neighbour search" in flat
    for code in WARNING_CODES:
        assert code in doc, code
    assert "no offset paging" in doc.lower() or "no from_offset" in doc.lower()
    assert "Bedrock" in doc


def test_readme_lists_search_nlp_and_keeps_it_out_of_autoapprove():
    assert "`search_nlp`" in README_TEXT
    auto = re.search(r'"autoApprove":\s*\[(.*?)\]', README_TEXT, re.S)
    assert auto and "search_nlp" not in auto.group(1)
    assert "search_nlp" in CLAUDE_TEXT, "Rule 4's three-place list must name the tool"


def test_the_execution_listings_name_the_system_reindex_trigger_type():
    """The backfill's runs carry the system trigger value System-Reindex (#1135). list_executions names the
    request values and that stored value, and says a system trigger value or a group shows system runs;
    list_workflow_executions points to it rather than repeating them (Mandatory Rule 11)."""
    text = " ".join(_docstring_of("list_executions").split())
    assert "'manual', 'fileUpload', or a system value such as 'System-Reindex'" in text
    assert "or a system trigger_type or group_id is given" in text
    assert "systemReindex" not in text, "the earlier request value is refused by the API"
    per_asset = " ".join(_docstring_of("list_workflow_executions").split())
    assert "Filters, SKIPPED rows and system runs: as on list_executions" in per_asset
    assert "System-Reindex" not in per_asset


def test_search_nlp_usage_fields_are_sent_only_when_asked():
    """#3103: the usage parameters become the route's own fields; nothing new is sent without them."""
    plain = server._build_nlp_search_request("pump", None, "file", 25, False, None, None, True)
    assert not {"favoritesOnly", "includeMetrics", "totalDownloadsMin", "totalDownloadsMax",
                "lastUploadFrom", "lastUploadTo"} & set(plain)
    request = server._build_nlp_search_request(
        "pump", None, "asset", 25, False, None, None, True, favorites_only=True, include_metrics=True,
        downloads_min=2, downloads_max=8, last_upload_from="2026-12-01", last_upload_to="2026-12-30")
    assert request["favoritesOnly"] is True and request["includeMetrics"] is True
    assert (request["totalDownloadsMin"], request["totalDownloadsMax"]) == (2, 8)
    assert (request["lastUploadFrom"], request["lastUploadTo"]) == ("2026-12-01", "2026-12-30")


@pytest.mark.parametrize("kwargs", [
    {"downloads_min": 5, "downloads_max": 2},
    {"downloads_min": -1},
    {"entity_type": "asset", "last_upload_from": "soon"},
    {"entity_type": "file", "last_upload_from": "2026-12-01"},
])
def test_search_nlp_refuses_a_bad_usage_range_before_the_call(kwargs):
    entity_type = kwargs.pop("entity_type", "asset")
    with pytest.raises(ValueError):
        server._build_nlp_search_request("pump", None, entity_type, 25, False, None, None, True, **kwargs)
