"""The upload session tools (#2929): tiers, toolsets, the requests they send, token paging, errors as
data, and the CLI-only exclusion of every other upload session method."""

import importlib
import os
import re
from unittest.mock import MagicMock

import pytest

from vams_mcp import server as server_module
from vams_mcp import toolsets
from vamscli.utils.exceptions import UploadSessionExpiredError, UploadSessionsUnavailableError

GATE_VARS = ("VAMS_ENABLE_WRITES", "VAMS_ENABLE_DESTRUCTIVE")
SESSION_ID = "0b7f3c1e-1111-4222-8333-444455556666"


def _mock_client(monkeypatch):
    client = MagicMock()
    client.config = server_module.CONFIG
    client.unwrap_message = server_module.VamsClient.unwrap_message
    client.paginate = lambda *a, **k: server_module.VamsClient.paginate(client, *a, **k)
    monkeypatch.setattr(server_module, "CLIENT", client)
    return client


@pytest.fixture
def reads(monkeypatch):
    return _mock_client(monkeypatch)


@pytest.fixture
def gated(monkeypatch):
    for name in GATE_VARS:
        os.environ[name] = "true"
    importlib.reload(server_module)
    try:
        assert server_module.CONFIG.enable_destructive
        yield server_module, _mock_client(monkeypatch)
    finally:
        for name in GATE_VARS:
            os.environ.pop(name, None)
        importlib.reload(server_module)


def _def_line(name):
    source = server_module.__loader__.get_source(server_module.__name__).splitlines()
    return next(i for i, line in enumerate(source) if re.match(rf"\s*def {name}\(", line))


def _line_of(text):
    source = server_module.__loader__.get_source(server_module.__name__).splitlines()
    return next(i for i, line in enumerate(source) if line.startswith(text))


def test_tools_sit_in_their_tiers():
    writes = _line_of("if CONFIG.enable_writes:")
    destructive = _line_of("if CONFIG.enable_destructive:")
    main = _line_of("def main()")
    for name in ("list_upload_sessions", "get_upload_session"):
        assert _def_line(name) < writes, f"{name} is a read tool"
    assert destructive < _def_line("cancel_upload_session") < main


@pytest.mark.asyncio
async def test_cancel_is_off_by_default_and_the_reads_are_on():
    tools = {tool.name for tool in await server_module.mcp.list_tools()}
    assert {"list_upload_sessions", "get_upload_session"} <= tools
    assert "cancel_upload_session" not in tools


@pytest.mark.asyncio
async def test_annotations_follow_the_tier(gated):
    module, _ = gated
    by_name = {t.name: t.model_dump(by_alias=True) for t in await module.mcp.list_tools()}
    for name in ("list_upload_sessions", "get_upload_session"):
        assert by_name[name]["annotations"]["readOnlyHint"] is True
        assert by_name[name]["title"]
    cancel = by_name["cancel_upload_session"]
    assert cancel["annotations"]["destructiveHint"] is True and cancel["annotations"]["readOnlyHint"] is False
    assert cancel["title"]


def test_tool_sets():
    for name in ("list_upload_sessions", "get_upload_session"):
        assert name in toolsets.CONSUMER and name in toolsets.OPERATOR
    assert "cancel_upload_session" in toolsets.OPERATOR
    assert "cancel_upload_session" not in toolsets.CONSUMER


def test_list_forwards_filters_and_maps_the_token(reads):
    reads.api.list_upload_sessions.side_effect = [
        {"sessions": [{"sessionId": "a", "canResume": True}], "nextToken": "t1"},
        {"sessions": [{"sessionId": "b", "canResume": False}]},
    ]
    result = server_module.list_upload_sessions(status="OPEN", database_id="db", asset_id="as",
                                                starting_token="t0")
    assert [r["sessionId"] for r in result["Items"]] == ["a", "b"]
    assert "NextToken" not in result and "truncated" not in result
    first, second = reads.api.list_upload_sessions.call_args_list
    assert first.kwargs["next_token"] == "t0" and second.kwargs["next_token"] == "t1"
    assert first.kwargs["status"] == "OPEN" and first.kwargs["database_id"] == "db"
    assert first.kwargs["asset_id"] == "as"


def test_list_returns_the_token_when_the_bound_stops_it(reads):
    reads.api.list_upload_sessions.return_value = {"sessions": [{"sessionId": "a"}], "nextToken": "more"}
    result = server_module.list_upload_sessions(max_items=1)
    assert result["truncated"] is True and result["NextToken"] == "more"
    assert reads.api.list_upload_sessions.call_args.kwargs["page_size"] == 1


def test_get_without_files_reads_the_head_only(reads):
    reads.api.get_upload_session.return_value = {"sessionId": SESSION_ID, "status": "OPEN", "canAbort": True}
    result = server_module.get_upload_session(SESSION_ID)
    assert result["status"] == "OPEN"
    reads.api.list_upload_session_files.assert_not_called()


def test_get_with_files_pages_them(reads):
    reads.api.get_upload_session.return_value = {"sessionId": SESSION_ID, "status": "OPEN"}
    reads.api.list_upload_session_files.return_value = {
        "files": [{"fileId": "f1", "state": "FAILED"}], "nextToken": "ft"}
    result = server_module.get_upload_session(SESSION_ID, include_files=True, file_state="FAILED",
                                              max_items=1, starting_token="ft0")
    assert result["status"] == "OPEN"
    assert result["files"]["Items"] == [{"fileId": "f1", "state": "FAILED"}]
    assert result["files"]["truncated"] is True and result["files"]["NextToken"] == "ft"
    args = reads.api.list_upload_session_files.call_args
    assert args.args == (SESSION_ID,)
    assert args.kwargs["state"] == "FAILED" and args.kwargs["next_token"] == "ft0"


def test_expired_and_unavailable_are_returned_as_data(reads):
    reads.api.get_upload_session.side_effect = UploadSessionExpiredError("expired")
    out = server_module.get_upload_session(SESSION_ID)
    assert out["error_type"] == "UploadSessionExpiredError" and "error" in out
    reads.api.list_upload_sessions.side_effect = UploadSessionsUnavailableError("not available")
    out = server_module.list_upload_sessions()
    assert out["error_type"] == "UploadSessionsUnavailableError"


def test_cancel_calls_the_cli_method(gated):
    module, client = gated
    client.api.cancel_upload_session.return_value = {"status": "CANCELLED"}
    assert module.cancel_upload_session(SESSION_ID) == {"status": "CANCELLED"}
    client.api.cancel_upload_session.assert_called_once_with(SESSION_ID)


def test_cancel_failure_is_returned_as_data(gated):
    module, client = gated
    client.api.cancel_upload_session.side_effect = UploadSessionExpiredError("expired")
    assert module.cancel_upload_session(SESSION_ID)["error_type"] == "UploadSessionExpiredError"


def test_descriptions_state_the_contract():
    lst = " ".join((server_module.list_upload_sessions.__doc__ or "").split())
    assert "own" in lst and "canResume" in lst and "starting_token" in lst
    assert "cannot upload" in lst
    source = server_module.__loader__.get_source(server_module.__name__)
    assert "Not reversible" in source[source.index("def cancel_upload_session"):][:700]


def test_upload_stays_cli_only_in_the_manifest():
    from tests import api_coverage

    for method in ("create_upload_session", "register_upload_session_files", "get_upload_session_part_urls",
                   "get_upload_session_files_part_urls", "complete_upload_session_file",
                   "complete_upload_session_files", "complete_upload_session", "skip_upload_session_file"):
        assert method in api_coverage.EXCLUDED, method
        assert "CLI-only" in api_coverage.EXCLUDED[method]
    assert api_coverage.TOOLS["list_upload_session_files"] == ("get_upload_session",)
