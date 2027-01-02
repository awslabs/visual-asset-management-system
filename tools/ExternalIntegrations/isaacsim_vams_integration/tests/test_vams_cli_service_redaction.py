"""Tests for the one scrub the Isaac Sim connector's CLI wrapper applies to command output.

Command stderr, the text of a CLI error document and the DEBUG lines all go through ``_scrub_output``.
Each case below pairs text that must lose its sensitive part with ordinary error text that must stay
readable.
"""

import json
import logging

import pytest

from vams.connector.isaacsim import vams_cli_service as module
from vams.connector.isaacsim.vams_cli_service import VamsCliError

SECRET = "FAKE-SESSION-TOKEN-0123456789"

LEAKING = {
    "xml": f"Download failed: <?xml version='1.0'?><Error><Token-0>{SECRET}</Token-0></Error>",
    "xml element": f"Download failed: <Error><Code>ExpiredToken</Code><Token-0>{SECRET}</Token-0></Error>",
    "escaped xml": f"Download failed: &lt;Error&gt;&lt;Token-0&gt;{SECRET}&lt;/Token-0&gt;&lt;/Error&gt;",
    "json body": f'Download failed: {{"Code": "ExpiredToken", "Token-0": "{SECRET}"}}',
    "json error object": f'Download failed: {{"Error": {{"Code": "ExpiredToken", "Token-0": "{SECRET}"}}}}',
    "plain code text": f"Download failed: Code: ExpiredToken Message: expired Token-0: {SECRET}",
    "plain token text": f"Download failed: Token-0: {SECRET}",
    "bare amz pair": f"Download failed: x-amz-security-token={SECRET}",
    "bare signature": f"Download failed: X-Amz-Signature: {SECRET} after 3s",
    "url query": f"Download failed: https://b.s3.amazonaws.com/a.glb?X-Amz-Signature={SECRET}",
}


@pytest.mark.parametrize("name", sorted(LEAKING))
def test_a_sensitive_value_is_dropped(name):
    scrubbed = module._scrub_output(LEAKING[name], 500)
    assert SECRET not in scrubbed
    assert scrubbed.startswith("Download failed")


@pytest.mark.parametrize("text", [
    "Connection refused to https://vams.example.com/api/assets after 3 attempts",
    "HTTP Status Code: 403 returned for /a.glb",
    "Download of /a<b.glb failed: Access denied",
    'File "{x}" not found',
    "Message: no space left on device",
    "Error: the file is open in another program",
])
def test_ordinary_error_text_is_kept(text):
    assert module._scrub_output(text, 500) == text


def test_the_text_is_bounded_after_the_cut():
    text = "a" * 2000
    assert module._scrub_output(text, 500) == "a" * 500
    assert module._scrub_output(None, 500) == ""


def test_a_response_inside_the_bound_is_removed_not_just_the_tail():
    text = "short " + f"<Error><Token-0>{SECRET}</Token-0></Error>" + "x" * 1000
    assert module._scrub_output(text, 500) == "short "


@pytest.mark.parametrize("name", sorted(LEAKING))
def test_a_cli_error_document_text_is_scrubbed(name):
    error = module._cli_error(LEAKING[name], "Error")
    assert SECRET not in str(error)
    assert str(error).startswith("Download failed")


def test_a_cli_error_keeps_its_refusal_class_and_ordinary_text():
    refused = module._cli_error("Authentication failed: sign in again", "Error")
    assert isinstance(refused, module.VamsAccessDeniedError)
    assert str(refused) == "Authentication failed: sign in again"


class _Completed:
    def __init__(self, returncode, stdout="", stderr=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


def _service(monkeypatch, stderr, stdout=""):
    monkeypatch.setattr(module.VamsCliService, "_verify_cli_installed", lambda self: None)
    monkeypatch.setattr(module.subprocess, "run", lambda *a, **k: _Completed(1, stdout, stderr))
    return module.VamsCliService()


def _failure(service):
    with pytest.raises(VamsCliError) as excinfo:
        service._execute_command(["assets", "list"])
    return str(excinfo.value)


def test_stderr_in_the_failure_message_is_scrubbed_and_bounded(monkeypatch):
    service = _service(monkeypatch, f"Download failed: x-amz-security-token={SECRET}\n" + "z" * 5000)
    message = _failure(service)
    assert SECRET not in message
    assert message.startswith("Command failed (exit 1): Download failed")


def test_a_long_stderr_is_bounded(monkeypatch):
    message = _failure(_service(monkeypatch, "z" * 5000))
    assert len(message) < 600


def test_ordinary_stderr_stays_readable(monkeypatch):
    assert _failure(_service(monkeypatch, "Connection refused\n")) == "Command failed (exit 1): Connection refused"


def test_a_cli_error_document_in_stdout_is_scrubbed(monkeypatch):
    stdout = json.dumps({"error": LEAKING["plain code text"], "error_type": "Error"})
    message = _failure(_service(monkeypatch, "", stdout))
    assert SECRET not in message and message.startswith("Download failed")


def test_the_debug_log_is_scrubbed(monkeypatch, caplog):
    service = _service(monkeypatch, LEAKING["json body"])
    with caplog.at_level(logging.DEBUG, logger=module.logger.name):
        _failure(service)
    assert "stderr: Download failed" in caplog.text
    assert SECRET not in caplog.text
