"""The MCP `list_databases` description says `include_deleted=True` returns only deleted databases (issue #1425)."""

from vams_mcp import server


def test_list_databases_description_says_only_deleted():
    description = " ".join((server.list_databases.__doc__ or "").split())
    assert "ONLY deleted ones" in description
    assert "adds deleted ones" not in description
