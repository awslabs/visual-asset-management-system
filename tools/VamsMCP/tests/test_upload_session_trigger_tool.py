"""The uploadSession workflow trigger (#2935): `set_workflow_trigger` passes the session fields through to
the API unchanged, its description names them, and the README and docs-site page describe them."""

import importlib
import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from vams_mcp import server as server_module

GATE_VARS = ("VAMS_ENABLE_WRITES", "VAMS_ENABLE_DESTRUCTIVE")
SESSION_FIELDS = (
    "fileMatchMode", "outcome", "assetNamePattern", "minFiles", "maxFiles", "minTotalBytes", "maxTotalBytes",
)
REPO = Path(__file__).resolve().parents[3]


@pytest.fixture
def gated(monkeypatch):
    for name in GATE_VARS:
        os.environ[name] = "true"
    importlib.reload(server_module)
    client = MagicMock()
    client.config = server_module.CONFIG
    client.unwrap_message = server_module.VamsClient.unwrap_message
    monkeypatch.setattr(server_module, "CLIENT", client)
    try:
        yield server_module, client
    finally:
        for name in GATE_VARS:
            os.environ.pop(name, None)
        importlib.reload(server_module)


def test_the_set_tool_sends_the_session_fields_unchanged(gated):
    server, client = gated
    body = {
        "enabled": True,
        "inputFileFilters": {"allow": ["*.glb"], "exclude": []},
        "fileMatchMode": "all",
        "outcome": "completedWithSkips",
        "assetNamePattern": "Chair*",
        "minFiles": 2,
        "maxFiles": 50,
        "minTotalBytes": 0,
        "maxTotalBytes": 53687091200,
    }
    saved = {"triggerType": "uploadSession", "warnings": ["This workflow also has an enabled file upload trigger."]}
    client.api.set_workflow_trigger.return_value = {"message": saved}
    result = server.set_workflow_trigger("db", "wf", "uploadSession", body)
    client.api.set_workflow_trigger.assert_called_once_with("db", "wf", "uploadSession", body)
    assert result["warnings"] == saved["warnings"]


def test_the_set_tool_description_names_the_trigger_and_every_field(gated):
    doc = " ".join(gated[0].set_workflow_trigger.__doc__.split()) if gated[0].set_workflow_trigger.__doc__ else ""
    if not doc:  # the decorated callable may drop __doc__; read the registered tool instead
        import asyncio
        tools = asyncio.run(gated[0].mcp.list_tools())
        doc = next(t.description for t in tools if t.name == "set_workflow_trigger")
    assert "uploadSession" in doc
    for field in SESSION_FIELDS:
        assert field in doc, field
    assert "warnings" in doc


def test_the_read_tool_descriptions_name_the_trigger_key():
    source = Path(server_module.__file__).read_text(encoding="utf-8")
    assert "'fileUpload', 'uploadSession', or 'type#triggerId'" in source


@pytest.mark.parametrize("path", [
    "tools/VamsMCP/README.md",
    "documentation/docusaurus-site/docs/mcp/mcp-server.md",
])
def test_the_docs_describe_the_session_trigger_fields(path):
    text = " ".join((REPO / path).read_text(encoding="utf-8").split())
    assert "uploadSession" in text
    for field in SESSION_FIELDS:
        assert field in text, (path, field)
