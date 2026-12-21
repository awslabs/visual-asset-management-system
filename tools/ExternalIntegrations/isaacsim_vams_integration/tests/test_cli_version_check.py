"""The connector checks the installed vamscli version and says what to do, instead of a blank field or a
non-zero exit with no cause (#2376)."""
import json
import subprocess
import sys
import types

import pytest

from vams.connector.isaacsim import content_connection as cc
from vams.connector.isaacsim import vams_cli_service as module
from vams.connector.isaacsim.storage_adapter import cli_version as cv


@pytest.mark.parametrize("text,expected", [
    ("VamsCLI version 2.7.0\n", (2, 7, 0)),
    ("VamsCLI version 2.10.3-rc1", (2, 10, 3)),
    ("2.6.7", (2, 6, 7)),
    ("", None), (None, None), ("no version here", None),
    # a wrapper that prints another dotted number first is not an old CLI
    ("urllib3 1.26.5\nVamsCLI version 2.7.0\n", (2, 7, 0)),
    ("urllib3 1.26.5\n", None),
    ("warning: python 3.9.1 is old\n", None),
])
def test_parse_version(text, expected):
    assert cv.parse_version(text) == expected


def test_versions_compare_numerically_not_as_text():
    assert cv.version_problem((2, 10, 0), (2, 7, 0)) is None
    assert cv.version_problem((2, 6, 9), (2, 7, 0)) is not None


def test_the_message_names_both_versions_and_the_fix():
    problem = cv.version_problem((2, 6, 5), (2, 7, 0), "The thing")
    assert "2.7.0" in problem and "2.6.5" in problem and "tools/VamsCLI" in problem


def test_an_unreadable_version_never_blocks():
    assert cv.version_problem(None, (2, 7, 0)) is None


def test_the_minimums_match_the_documented_requirements():
    assert cv.MIN_CLI_VERSION_STORAGE_ADAPTER == (2, 7, 0)  # APIClient(bearer_token=...) is new in 2.7.0
    assert cv.MIN_CLI_VERSION <= cv.MIN_CLI_VERSION_STORAGE_ADAPTER


def _service(monkeypatch, stdout, returncode=0):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, returncode, stdout=stdout, stderr="")

    monkeypatch.setattr(module.shutil, "which", lambda _: "/bin/vamscli")
    monkeypatch.setattr(module.subprocess, "run", fake_run)
    return module.VamsCliService(profile="p"), calls


def test_an_old_cli_raises_a_version_error_with_a_clear_message(monkeypatch):
    service, calls = _service(monkeypatch, "VamsCLI version 2.6.0\\n".replace("\\n", "\n"))
    with pytest.raises(module.VamsCliVersionError) as error:
        service.check_cli_version()
    assert "2.6.7" in str(error.value) and "2.6.0" in str(error.value)
    assert calls == [["vamscli", "--version"]]


def test_a_current_cli_passes_and_is_read_once(monkeypatch):
    service, calls = _service(monkeypatch, "VamsCLI version 2.7.0\n")
    service.check_cli_version()
    service.check_cli_version((2, 7, 0))
    assert len(calls) == 1


def test_an_unreadable_version_output_passes(monkeypatch):
    service, _ = _service(monkeypatch, "garbled")
    service.check_cli_version()


def test_the_content_window_refuses_an_old_cli_before_starting_the_adapter(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    python = bin_dir / "python"
    python.write_text("#!/bin/sh\n")
    python.chmod(0o755)
    vamscli = bin_dir / "vamscli"
    vamscli.write_text("#!/bin/sh\n")
    vamscli.chmod(0o755)
    launched = []

    def run(args, **kwargs):
        return subprocess.CompletedProcess(args, 0, stdout="2.6.7\n", stderr="")

    client = types.SimpleNamespace(register_storage_auth_callback=None, set_storage_access_token=None,
                                   register_storage_from_discovery=None)
    connection = cc.VamsContentConnection("p", str(vamscli), omni_client=client,
                                          popen=lambda *a, **k: launched.append(a), run=run)
    with pytest.raises(cc.ContentConnectionError) as error:
        connection.start()
    assert "2.7.0" in str(error.value) and "2.6.7" in str(error.value)
    assert launched == []


def test_installed_cli_version_reads_the_environment(monkeypatch):
    seen = []

    def run(args, **kwargs):
        seen.append(args)
        return subprocess.CompletedProcess(args, 0, stdout="2.7.1\n", stderr="")

    assert cc.installed_cli_version("/py", run) == (2, 7, 1)
    assert seen[0][0] == "/py"
    assert cc.installed_cli_version("/py", lambda *a, **k: (_ for _ in ()).throw(OSError())) is None


def test_the_adapter_process_exits_with_the_message_on_an_old_cli(monkeypatch, capsys):
    from vams.connector.isaacsim.storage_adapter import server

    fake = types.ModuleType("vamscli.version")
    fake.get_version = lambda: "2.6.9"
    monkeypatch.setitem(sys.modules, "vamscli", types.ModuleType("vamscli"))
    monkeypatch.setitem(sys.modules, "vamscli.version", fake)
    assert server.main(["--profile", "p"]) == 2
    assert "needs VAMS CLI 2.7.0 or later" in capsys.readouterr().err


def _start(monkeypatch, version_text):
    """Run the extension's on_startup with Kit stubs and a fake `vamscli --version`; returns what it opened."""
    from vams.connector.isaacsim import extension as ex

    monkeypatch.setattr(module.shutil, "which", lambda _: "/bin/vamscli")
    monkeypatch.setattr(module.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(
        cmd, 0, stdout=version_text, stderr=""))
    settings = types.SimpleNamespace(get=lambda key: None)
    monkeypatch.setattr(ex.carb, "settings", types.SimpleNamespace(get_settings=lambda: settings))
    monkeypatch.setattr(ex, "_defer", lambda fn: None)
    extension = ex.VamsConnectorExtension()
    shown = []
    extension._show_error_window = lambda title, message: shown.append((title, message))
    extension._init_state = lambda: shown.append(("INIT_STATE", ""))
    extension._build_window = lambda: shown.append(("BUILD_WINDOW", ""))
    extension.on_startup("test-ext")
    return shown


def test_startup_with_an_old_cli_opens_the_too_old_window_and_no_panel(monkeypatch):
    shown = _start(monkeypatch, "VamsCLI version 2.6.6\n")
    assert [title for title, _ in shown] == ["VAMS CLI Too Old"]
    assert "2.6.7" in shown[0][1] and "2.6.6" in shown[0][1]


@pytest.mark.parametrize("text", ["VamsCLI version 2.6.7\n", "VamsCLI version 2.7.0\n", "garbled"])
def test_startup_with_a_supported_or_unreadable_cli_builds_the_panel(monkeypatch, text):
    assert [title for title, _ in _start(monkeypatch, text)] == ["INIT_STATE", "BUILD_WINDOW"]
