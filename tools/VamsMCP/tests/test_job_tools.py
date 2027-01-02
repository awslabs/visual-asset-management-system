"""The core job tools: gate tiers, annotations, the requests they send, typed errors as data, the
outcome checks and the README autoApprove sample."""

import importlib
import os
import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from vams_mcp import annotations
from vams_mcp import server as server_module
from vamscli.utils.exceptions import JobLimitError, JobNotCancellableError, JobNotFoundError

README = Path(server_module.__file__).resolve().parents[1] / "README.md"
GATE_VARS = ("VAMS_ENABLE_WRITES", "VAMS_ENABLE_DESTRUCTIVE")


@pytest.fixture
def gated(monkeypatch):
    for name in GATE_VARS:
        os.environ[name] = "true"
    importlib.reload(server_module)
    try:
        client = MagicMock()
        client.unwrap_message = server_module.VamsClient.unwrap_message
        client.config = server_module.CONFIG
        monkeypatch.setattr(server_module, "CLIENT", client)
        yield server_module, client
    finally:
        for name in GATE_VARS:
            os.environ.pop(name, None)
        importlib.reload(server_module)


@pytest.fixture
def reads(monkeypatch):
    client = MagicMock()
    client.config = server_module.CONFIG
    client.unwrap_message = server_module.VamsClient.unwrap_message
    client.paginate = lambda *a, **k: server_module.VamsClient.paginate(client, *a, **k)
    monkeypatch.setattr(server_module, "CLIENT", client)
    return client


def _source():
    return server_module.__loader__.get_source(server_module.__name__).splitlines()


def _line_of(text):
    return next(i for i, line in enumerate(_source()) if line.startswith(text))


def _def_line(name):
    return next(i for i, line in enumerate(_source()) if re.match(rf"\s*def {name}\(", line))


def test_tools_sit_in_their_tiers():
    writes = _line_of("if CONFIG.enable_writes:")
    destructive = _line_of("if CONFIG.enable_destructive:")
    main = _line_of("def main()")
    for name in ("list_job_kinds", "list_jobs", "get_job"):
        assert _def_line(name) < writes, f"{name} is a read tool"
    assert writes < _def_line("create_job") < destructive
    assert destructive < _def_line("cancel_job") < main


@pytest.mark.asyncio
async def test_gated_job_tools_are_off_by_default():
    names = {tool.name for tool in await server_module.mcp.list_tools()}
    assert {"list_job_kinds", "list_jobs", "get_job"} <= names
    assert not names & {"create_job", "cancel_job"}


@pytest.mark.asyncio
async def test_annotations_follow_the_tier(gated):
    module, _ = gated
    tools = {tool.name: tool for tool in await module.mcp.list_tools()}
    for name in ("list_job_kinds", "list_jobs", "get_job"):
        assert tools[name].annotations.read_only_hint is True
    assert tools["create_job"].annotations == annotations.COMPUTE
    assert tools["cancel_job"].annotations == annotations.DESTRUCTIVE_COMPUTE


def test_list_jobs_forwards_every_filter_and_the_token(reads):
    reads.api.list_jobs.return_value = {"Items": [{"jobId": "j1"}]}
    result = server_module.list_jobs(
        kind="core.Example", state="RUNNING", database_id="db", asset_id="a1",
        all_users=True, starting_token="tok",
    )
    kwargs = reads.api.list_jobs.call_args.kwargs
    assert kwargs["kind"] == "core.Example" and kwargs["state"] == "RUNNING"
    assert kwargs["database_id"] == "db" and kwargs["asset_id"] == "a1"
    assert kwargs["all_users"] is True and kwargs["starting_token"] == "tok"
    assert kwargs["page_size"] <= 100
    assert result["Items"] == [{"jobId": "j1"}]


def test_list_jobs_reports_an_unfinished_walk(reads):
    reads.api.list_jobs.return_value = {"Items": [{"jobId": "j1"}], "NextToken": "more"}
    result = server_module.list_jobs(max_items=1)
    assert result["truncated"] is True and result["NextToken"] == "more"


def test_list_job_kinds_and_get_job_pass_through(reads):
    reads.api.list_job_kinds.return_value = {"Items": []}
    reads.api.get_job.return_value = {"jobId": "j1", "state": "RUNNING"}
    assert server_module.list_job_kinds() == {"Items": []}
    assert server_module.get_job("j1")["state"] == "RUNNING"
    reads.api.get_job.assert_called_once_with("j1")


def test_get_job_not_found_is_data(reads):
    reads.api.get_job.side_effect = JobNotFoundError("Job not found")
    result = server_module.get_job("nope")
    assert result["error_type"] == "JobNotFoundError" and "not found" in result["error"]


def test_create_job_sends_kind_and_params(gated):
    module, client = gated
    client.api.create_job.return_value = {"jobId": "j1", "state": "QUEUED"}
    assert module.create_job("core.Example", {"n": 1})["jobId"] == "j1"
    client.api.create_job.assert_called_once_with("core.Example", {"n": 1})


def test_create_job_limit_error_is_data(gated):
    module, client = gated
    client.api.create_job.side_effect = JobLimitError("Too many open jobs of this kind")
    result = module.create_job("core.Example")
    assert result["error_type"] == "JobLimitError" and "Too many open jobs" in result["error"]


def test_cancel_job_and_its_refusal(gated):
    module, client = gated
    client.api.cancel_job.return_value = {"jobId": "j1", "state": "CANCELLED"}
    assert module.cancel_job("j1")["state"] == "CANCELLED"
    client.api.cancel_job.side_effect = JobNotCancellableError("Job cannot be cancelled")
    assert module.cancel_job("j1")["error_type"] == "JobNotCancellableError"


def test_get_job_output_url_is_a_write_tool_kept_out_of_autoapprove(gated):
    module, client = gated
    client.api.get_job_output_url.return_value = {"url": "https://x/y", "expiresInSeconds": 60}
    assert module.get_job_output_url("j1", "o1")["expiresInSeconds"] == 60
    client.api.get_job_output_url.assert_called_once_with("j1", "o1")
    assert "autoApprove" in module.get_job_output_url.__doc__
    assert writes_line() < _def_line("get_job_output_url") < _line_of("if CONFIG.enable_destructive:")
    assert '"get_job_output_url"' not in _autoapprove_sample()


def test_get_job_output_url_not_found_is_data(gated):
    module, client = gated
    client.api.get_job_output_url.side_effect = JobNotFoundError("Job output not found")
    result = module.get_job_output_url("j1", "nope")
    assert result["error_type"] == "JobNotFoundError" and "Job output not found" in result["error"]


@pytest.mark.asyncio
async def test_get_job_output_url_is_gated_and_annotated(gated):
    module, _ = gated
    tools = {tool.name: tool for tool in await module.mcp.list_tools()}
    assert tools["get_job_output_url"].annotations == annotations.WRITE


def writes_line():
    return _line_of("if CONFIG.enable_writes:")


def _autoapprove_sample():
    text = README.read_text()
    sample = text[text.index('"autoApprove"'):]
    return sample[: sample.index("]")]


def test_outcome_checks_name_the_read_tools():
    assert server_module.outcome_check_tool("create_job") == "list_jobs"
    assert server_module.outcome_check_tool("cancel_job") == "get_job"
    assert server_module.outcome_check_tool("get_job_output_url") == "get_job"


def test_docstrings_state_the_contract(gated):
    module, _ = gated
    assert "autoApprove" in module.create_job.__doc__
    assert "starting_token" in server_module.list_jobs.__doc__
    assert "truncated" in server_module.list_jobs.__doc__


def test_readme_autoapprove_sample_has_only_the_reads():
    text = README.read_text()
    sample = text[text.index('"autoApprove"'):]
    sample = sample[: sample.index("]")]
    for name in ("list_job_kinds", "list_jobs", "get_job"):
        assert f'"{name}"' in sample
    assert '"create_job"' not in sample and '"cancel_job"' not in sample


def test_the_job_result_model_names_what_an_agent_needs():
    """Q-5: the typed Job shape tells an agent where output ids come from and what the reason is."""
    from vams_mcp import results

    fields = results.Job.model_fields if hasattr(results.Job, "model_fields") else results.Job.__fields__
    for name in ("stateReason", "outputs", "capabilities", "databaseId", "assetId"):
        assert name in fields
    outputs = fields["outputs"]
    description = getattr(outputs, "description", None) or outputs.field_info.description
    assert "get_job_output_url" in description
