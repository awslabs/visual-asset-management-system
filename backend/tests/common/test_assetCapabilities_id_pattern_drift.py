# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""One capability id shape and one list bound across the repository (#3001).

The backend (`common/assetCapabilities.py`) owns `ASSET_CAPABILITY_ID_REGEX` and `MAX_CAPABILITIES_PER_LIST`.
The web workflow-trigger draft, the CLI search options, the MCP search tool and the two search request
schemas of the OpenAPI file each repeat them, because none of those can import the backend. This test reads
each copy from its source file and fails when one drifts.
"""

import re
from pathlib import Path

import common.assetCapabilities as caps

ROOT = Path(__file__).resolve().parents[3]
PATTERN = caps.ASSET_CAPABILITY_ID_REGEX.pattern
LIMIT = caps.MAX_CAPABILITIES_PER_LIST


def _read(relative):
    return (ROOT / relative).read_text(encoding="utf-8")


def _first(pattern, text):
    match = re.search(pattern, text)
    assert match, f"{pattern!r} not found"
    return match.group(1)


def test_the_web_constant_matches():
    text = _read("web/src/features/orchestration/workflows/triggerDraft.ts")
    assert _first(r"export const CAPABILITY_ID_PATTERN = /(.+?)/;", text) == PATTERN


def test_the_cli_constants_match():
    text = _read("tools/VamsCLI/vamscli/commands/search.py")
    assert _first(r'CAPABILITY_ID_PATTERN = re\.compile\(r"(.+?)"\)', text) == PATTERN
    assert int(_first(r"MAX_CAPABILITY_FILTER_IDS = (\d+)", text)) == LIMIT


def test_the_mcp_constants_match():
    text = _read("tools/VamsMCP/vams_mcp/server.py")
    assert _first(r'_CAPABILITY_ID_PATTERN = re\.compile\(r"(.+?)"\)', text) == PATTERN
    assert int(_first(r"_MAX_CAPABILITY_FILTER_IDS = (\d+)", text)) == LIMIT


def test_the_openapi_search_request_schemas_match():
    text = _read("documentation/VAMS_API.yaml")
    for schema in ("simpleSearchRequest", "searchRequest"):
        start = text.index(f"        {schema}:\n")
        block = text[start:start + 12000]
        field = block[block.index("assetCapabilities:"):]
        assert int(_first(r"maxItems: (\d+)", field)) == LIMIT, schema
        assert _first(r"pattern: ['\"](.+?)['\"]", field) == PATTERN, schema
