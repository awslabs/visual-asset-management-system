"""How the server and ``vams-mcp setup-remote`` find vamscli, which they import but the package does not
declare as a requirement.

vamscli is installed into the server's environment from the wheel built from tools/VamsCLI. When it is
not installed, a repository checkout still works through the sibling tools/VamsCLI directory; anywhere
else, importing the server and running ``vams-mcp setup-remote`` fail with the install steps rather than
a bare ModuleNotFoundError.
"""

import subprocess
import sys

import pytest

from vams_mcp import setup_remote, vamscli_import

INSTALL_STEPS = (
    "pip install build",
    "python -m build --wheel tools/VamsCLI",
    "pip install tools/VamsCLI/dist/vamscli-<version>-py3-none-any.whl",
)


@pytest.fixture
def vamscli_not_installed(monkeypatch):
    """Make every `import vamscli...` fail, and restore sys.modules and sys.path afterwards."""
    for name in [n for n in sys.modules if n == "vamscli" or n.startswith("vamscli.")]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setitem(sys.modules, "vamscli", None)
    monkeypatch.setattr(sys, "path", list(sys.path))


@pytest.fixture
def outside_a_checkout(monkeypatch, tmp_path):
    """Place the module where no sibling tools/VamsCLI directory exists."""
    monkeypatch.setattr(vamscli_import, "__file__", str(tmp_path / "VamsMCP" / "vams_mcp" / "vamscli_import.py"))


def test_installed_vamscli_is_used_as_is(monkeypatch, outside_a_checkout):
    # Control: vamscli is importable in the suite's environment, so nothing is added to sys.path.
    monkeypatch.setattr(sys, "path", list(sys.path))
    before = list(sys.path)
    vamscli_import.ensure_vamscli_importable()
    assert sys.path == before


def test_a_checkout_falls_back_to_the_sibling_vamscli_directory(vamscli_not_installed, monkeypatch, tmp_path):
    (tmp_path / "VamsCLI" / "vamscli").mkdir(parents=True)
    monkeypatch.setattr(vamscli_import, "__file__", str(tmp_path / "VamsMCP" / "vams_mcp" / "vamscli_import.py"))
    vamscli_import.ensure_vamscli_importable()
    assert sys.path[0] == str((tmp_path / "VamsCLI").resolve())


def test_without_vamscli_the_error_gives_the_wheel_install(vamscli_not_installed, outside_a_checkout):
    with pytest.raises(ImportError) as raised:
        vamscli_import.ensure_vamscli_importable()
    message = str(raised.value)
    assert message.startswith("vams-mcp needs the vamscli package")
    for step in INSTALL_STEPS:
        assert step in message


def test_setup_remote_without_vamscli_prints_the_install_steps(
    vamscli_not_installed, outside_a_checkout, tmp_path, capsys
):
    output = tmp_path / "auth.json"
    code = setup_remote.main([
        "--vams-url", "https://vams.example.com", "--resource-url", "https://mcp.example.com/mcp",
        "--client-id", "remoteclient", "--output", str(output),
    ])
    assert code == 1
    err = capsys.readouterr().err
    assert err.startswith("vams-mcp setup-remote: vams-mcp needs the vamscli package")
    for step in INSTALL_STEPS:
        assert step in err
    assert not output.exists()


def test_the_server_uses_the_same_check():
    # The server's client module runs the shared check when it is imported.
    from vams_mcp import client

    assert client.ensure_vamscli_importable is vamscli_import.ensure_vamscli_importable


def test_importing_the_server_without_vamscli_gives_the_install_steps(tmp_path):
    # A fresh interpreter, since this one has imported the client already: vamscli is blocked and the
    # sibling directory is out of reach, so importing the client must stop at its own check.
    program = (
        "import sys\n"
        "sys.modules['vamscli'] = None\n"
        "import vams_mcp.vamscli_import as vi\n"
        f"vi.__file__ = {str(tmp_path / 'VamsMCP' / 'vams_mcp' / 'vamscli_import.py')!r}\n"
        "try:\n"
        "    import vams_mcp.client\n"
        "except ImportError as exc:\n"
        "    print(type(exc).__name__, exc)\n"
        "else:\n"
        "    print('imported')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", program], cwd=tmp_path, capture_output=True, text=True, timeout=120
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("ImportError vams-mcp needs the vamscli package"), result.stdout
    for step in INSTALL_STEPS:
        assert step in result.stdout


def _sibling_without_its_dependencies(tmp_path):
    """A fresh-interpreter preamble in which `import vamscli` finds only a sibling tools/VamsCLI whose
    modules import a package that is not installed, as in a checkout where only VamsMCP is installed."""
    package = tmp_path / "VamsCLI" / "vamscli"
    (package / "commands").mkdir(parents=True)
    (package / "utils").mkdir()
    for init in (package, package / "commands", package / "utils"):
        (init / "__init__.py").write_text("")
    for module in ("constants.py", "version.py", "commands/setup.py", "utils/api_client.py"):
        (package / module).write_text("import vamscli_dependency_not_installed\n")
    sibling = str((tmp_path / "VamsCLI").resolve())
    return (
        "import importlib.machinery, sys\n"
        f"SIBLING = {sibling!r}\n"
        "class OnlyTheSibling:\n"
        "    @staticmethod\n"
        "    def find_spec(name, path=None, target=None):\n"
        "        if name != 'vamscli':\n"
        "            return None\n"
        "        spec = importlib.machinery.PathFinder.find_spec(name, [p for p in sys.path if p == SIBLING])\n"
        "        if spec is None:\n"
        "            raise ModuleNotFoundError('No module named vamscli', name='vamscli')\n"
        "        return spec\n"
        "for name in [n for n in sys.modules if n == 'vamscli' or n.startswith('vamscli.')]:\n"
        "    del sys.modules[name]\n"
        "sys.meta_path.insert(0, OnlyTheSibling)\n"
        "import vams_mcp.vamscli_import as vi\n"
        f"vi.__file__ = {str(tmp_path / 'VamsMCP' / 'vams_mcp' / 'vamscli_import.py')!r}\n"
    )


def test_setup_remote_names_a_missing_vamscli_dependency(tmp_path):
    output = tmp_path / "auth.json"
    program = _sibling_without_its_dependencies(tmp_path) + (
        "from vams_mcp import setup_remote\n"
        "code = setup_remote.main(['--vams-url', 'https://vams.example.com', '--resource-url',\n"
        f"    'https://mcp.example.com/mcp', '--client-id', 'remoteclient', '--output', {str(output)!r}])\n"
        "print('exit', code)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", program], cwd=tmp_path, capture_output=True, text=True, timeout=120
    )
    assert result.stdout.strip() == "exit 1", (result.stdout, result.stderr)
    assert result.stderr.startswith("vams-mcp setup-remote: vams-mcp needs the vamscli package"), result.stderr
    for step in INSTALL_STEPS:
        assert step in result.stderr
    assert "Missing module: vamscli_dependency_not_installed." in result.stderr
    assert "Traceback" not in result.stderr
    assert not output.exists()


def test_the_server_names_a_missing_vamscli_dependency(tmp_path):
    program = _sibling_without_its_dependencies(tmp_path) + (
        "try:\n"
        "    import vams_mcp.client\n"
        "except ImportError as exc:\n"
        "    print(type(exc).__name__, exc)\n"
        "else:\n"
        "    print('imported')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", program], cwd=tmp_path, capture_output=True, text=True, timeout=120
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("ImportError vams-mcp needs the vamscli package"), result.stdout
    for step in INSTALL_STEPS:
        assert step in result.stdout
    assert "Missing module: vamscli_dependency_not_installed." in result.stdout


def test_the_server_names_a_missing_dependency_of_the_modules_it_imports(tmp_path):
    # vamscli is installed but one of its dependencies is not: the server's own vamscli imports
    # (beyond the client's) stop at the check, which names the missing package.
    program = (
        "import sys\n"
        "sys.modules['aiohttp'] = None\n"
        "try:\n"
        "    import vams_mcp.server\n"
        "except ImportError as exc:\n"
        "    print(type(exc).__name__, exc)\n"
        "else:\n"
        "    print('imported')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", program], cwd=tmp_path, capture_output=True, text=True, timeout=120
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("ImportError vams-mcp needs the vamscli package"), result.stdout
    for step in INSTALL_STEPS:
        assert step in result.stdout
    assert "Missing module: aiohttp." in result.stdout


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
