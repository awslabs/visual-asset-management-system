"""How the server finds vamscli, which it imports but does not declare as a requirement.

vamscli is installed into the server's environment from the wheel built from tools/VamsCLI. When it is
not installed, a repository checkout still works through the sibling tools/VamsCLI directory; anywhere
else, importing the server fails with the install steps rather than a bare ModuleNotFoundError.
"""

import sys

import pytest

from vams_mcp import client


@pytest.fixture
def vamscli_not_installed(monkeypatch):
    """Make `import vamscli` fail, and restore sys.path afterwards."""
    monkeypatch.setitem(sys.modules, "vamscli", None)
    monkeypatch.setattr(sys, "path", list(sys.path))


def test_installed_vamscli_is_used_as_is(monkeypatch, tmp_path):
    # Control: vamscli is importable in the suite's environment, so nothing is added to sys.path.
    monkeypatch.setattr(sys, "path", list(sys.path))
    before = list(sys.path)
    monkeypatch.setattr(client, "__file__", str(tmp_path / "VamsMCP" / "vams_mcp" / "client.py"))
    client._ensure_vamscli_importable()
    assert sys.path == before


def test_a_checkout_falls_back_to_the_sibling_vamscli_directory(
    vamscli_not_installed, monkeypatch, tmp_path
):
    (tmp_path / "VamsCLI" / "vamscli").mkdir(parents=True)
    monkeypatch.setattr(client, "__file__", str(tmp_path / "VamsMCP" / "vams_mcp" / "client.py"))
    client._ensure_vamscli_importable()
    assert sys.path[0] == str((tmp_path / "VamsCLI").resolve())


def test_without_vamscli_the_error_gives_the_wheel_install(
    vamscli_not_installed, monkeypatch, tmp_path
):
    monkeypatch.setattr(client, "__file__", str(tmp_path / "VamsMCP" / "vams_mcp" / "client.py"))
    with pytest.raises(ImportError) as raised:
        client._ensure_vamscli_importable()
    message = str(raised.value)
    assert "python -m build --wheel tools/VamsCLI" in message
    assert "pip install tools/VamsCLI/dist/vamscli-<version>-py3-none-any.whl" in message


def test_the_built_package_does_not_require_vamscli():
    # The `cli` dependency group is uv's; the published [project] dependencies leave vamscli out.
    import tomllib
    from pathlib import Path

    pyproject = tomllib.loads(
        (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    )
    names = [
        dep.split(";")[0].split("[")[0].split("@")[0].strip().split(" ")[0]
        for dep in pyproject["project"]["dependencies"]
    ]
    assert "mcp>=1.10.0,<3.0.0" in pyproject["project"]["dependencies"]  # control: the list is read
    assert not [name for name in names if name.lower().startswith("vamscli")]
    assert pyproject["dependency-groups"]["cli"] == ["vamscli"]
    assert pyproject["tool"]["uv"]["default-groups"] == ["cli"]
