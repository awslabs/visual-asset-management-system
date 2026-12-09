# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""vamscli and vams-mcp are installed from files built from this repository, never by name.

Neither package is published to a package index. The CLI and the MCP server are installed from the
wheels built from `tools/VamsCLI` and `tools/VamsMCP` (or from those directories in editable mode for
development), so no file in the repository may ask an installer to resolve either name from an index.
The guard reads every tracked text file and fails on:

  * an install command that names `vamscli` or `vams-mcp` (any spelling PEP 503 folds to it, such as
    `vams_mcp` or `vams--mcp`) as a bare requirement: `pip`, `pip3`, `pip3.12` or `pip.exe` with
    `install`, `download` or `wheel`, options between `pip` and the subcommand included
    (`pip -q install`, `python -m pip --disable-pip-version-check install`), `uv pip install`,
    `uv add`, `uv tool install` / `uv tool run`, `uv run --with`, `uvx`, `pipx install` / `run` /
    `inject`, `poetry add`, `pdm add`, `easy_install`, and `conda` / `mamba` / `micromamba install`;
    a command continued over lines with a shell `\\` or a PowerShell backtick counts as one line;
  * the same commands written as a list of strings (`["pip", "install", ...]`, as in a Dockerfile exec
    form or a `subprocess` call);
  * a requirements file, or a conda environment file (its `pip:` list included), that lists either
    name;
  * a `pyproject.toml` that declares either name in `[project] dependencies`, an optional-dependency
    extra, `[build-system] requires` or a Poetry dependency table; a `[dependency-groups]` entry is
    allowed only when `[tool.uv.sources]` maps the name to a local path;
  * a `setup.py` that lists either name in its `setup(...)` requirements.

A wheel file, a directory, an editable path and a direct reference (`name @ url`) are not names, and
pass. Not checked: a command or requirement assembled at run time (a variable, string concatenation),
and a command split over lines any other way (a YAML folded or literal block). Durable (root CLAUDE.md
Rule 13): any of these can be written again.
"""

import ast
import re
import subprocess
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]

# Files that quote a by-name install on purpose, as the example a guard must catch.
QUOTED_AS_TEST_DATA = {
    "tools/VamsCLI/tests/test_install_sources.py",
    "infra/test/docs/isaacSimConnectorDocs.test.ts",
    "tools/ExternalIntegrations/isaacsim_vams_integration/tests/test_vams_cli_service_transport.py",
}

BINARY_SUFFIXES = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".ico",
    ".webp",
    ".bmp",
    ".pdf",
    ".zip",
    ".gz",
    ".tgz",
    ".whl",
    ".glb",
    ".gltf",
    ".bin",
    ".usdz",
    ".e57",
    ".las",
    ".laz",
    ".ply",
    ".mp4",
    ".mov",
    ".woff",
    ".woff2",
    ".ttf",
    ".eot",
    ".otf",
    ".jar",
    ".pyc",
    ".so",
    ".dll",
    ".exe",
    ".docx",
    ".xlsx",
}

NAME = r"(?:vamscli|vams[-_.]+mcp)"
# A bare requirement on one of the names: optional extras and an optional version specifier.
SPECIFIER = r"\s*(?:===|==|~=|!=|<=|>=|<|>)\s*[^\s,;]*"
BARE_REQUIREMENT = re.compile(
    rf"^{NAME}(?:\[[^\]]*\])?(?:{SPECIFIER}(?:\s*,{SPECIFIER})*)?$",
    re.IGNORECASE,
)
# Options between `pip` and its subcommand, each with an optional value (`-q`,
# `--disable-pip-version-check`, `--proxy http://host:8080`).
PIP_OPTIONS = r"(?:\s+-\S+(?:\s+(?!-|install\b|download\b|wheel\b)[^\s`;&|]+)?)*"
# An installer verb; the text after it up to the end of the command is checked token by token.
INSTALL_COMMAND = re.compile(
    r"(?:"
    rf"\bpip(?:3(?:\.\d+)?)?(?:\.exe)?(?=\s){PIP_OPTIONS}\s+(?:install|download|wheel)"
    r"|\buv(?:\s+-\S+)*\s+(?:pip\s+install|add|tool\s+(?:install|run))"
    r"|\buvx"
    r"|\bpipx\s+(?:install|run|inject)"
    r"|\b(?:poetry|pdm)\s+add"
    r"|\beasy_install"
    r"|\b(?:conda|mamba|micromamba)\s+install"
    r")\b([^`;&|\n#]*)",
    re.IGNORECASE,
)
# `uv run` installs only what `--with` names; the rest of the line is the command it runs.
UV_RUN = re.compile(r"\buv(?:\s+-\S+)*\s+run\b([^`;&|\n#]*)", re.IGNORECASE)
# A list of strings (`["pip", "install", ...]`): the quoted items of one bracketed list.
LIST_SPAN = re.compile(r"\[([^\[\]]*)\]")
QUOTED_ITEM = re.compile(r"\"([^\"\\\n]*)\"|'([^'\\\n]*)'")
LIST_INSTALLER = re.compile(
    r"^(?:.*[\\/])?(?:pip(?:3(?:\.\d+)?)?(?:\.exe)?|uv|uvx|pipx|poetry|pdm|conda|mamba|micromamba)$",
    re.IGNORECASE,
)
LIST_VERBS = {"install", "download", "wheel", "add", "inject"}
REQUIREMENTS_FILE = re.compile(
    r"(?:^|/)(?:[^/]*requirements[^/]*\.(?:txt|in)|constraints[^/]*\.txt|(?!MANIFEST\.in$)[^/]+\.in)$",
    re.IGNORECASE,
)


def _token_is_bare_name(tokens, index):
    token = tokens[index].strip("\"'").rstrip(".,:)")
    if token.startswith("-") and "=" in token:
        # `--with=vamscli` / `--from=vams-mcp`: the value after `=`.
        return any(BARE_REQUIREMENT.match(part) for part in token.split("=", 1)[1].split(","))
    if "@" in token:
        return False  # `name@url`: a direct reference
    if index + 1 < len(tokens) and tokens[index + 1].startswith("@"):
        return False  # `name @ url`
    return bool(BARE_REQUIREMENT.match(token))


def _joined(text):
    """`text` with shell (`\\`) and PowerShell (`` ` ``) line continuations joined into one line."""
    text = re.sub(r"\\\r?\n", " ", text)
    return re.sub(r"(?<=[ \t])`\r?\n", " ", text)


def _uv_run_withs(segment):
    """The requirements a `uv run` segment names with `--with` (comma-separated or repeated)."""
    tokens = segment.split()
    names = []
    for i, token in enumerate(tokens):
        if token == "--with" and i + 1 < len(tokens):
            names.extend(tokens[i + 1].split(","))
        elif token.startswith("--with="):
            names.extend(token.split("=", 1)[1].split(","))
    return names


def by_name_installs(text):
    """The install commands in `text` that name vamscli or vams-mcp as a bare requirement."""
    joined = _joined(text)
    hits = []
    for match in INSTALL_COMMAND.finditer(joined):
        tokens = match.group(1).split()
        if any(_token_is_bare_name(tokens, i) for i in range(len(tokens))):
            hits.append(match.group(0).strip())
    for match in UV_RUN.finditer(joined):
        withs = _uv_run_withs(match.group(1))
        if any(_token_is_bare_name(withs, i) for i in range(len(withs))):
            hits.append(match.group(0).strip())
    return hits


def list_form_installs(text):
    """Lists of strings that run an installer on vamscli or vams-mcp by name."""
    hits = []
    for span in LIST_SPAN.finditer(text):
        items = [a or b for a, b in QUOTED_ITEM.findall(span.group(1))]
        for i, item in enumerate(items):
            if item.lower() in LIST_VERBS and any(LIST_INSTALLER.match(x) for x in items[:i]):
                rest = items[i:][1:]
                if any(_token_is_bare_name(rest, j) for j in range(len(rest))):
                    hits.append(" ".join(span.group(0).split())[:200])
                break
    return hits


def _requirement_name(requirement):
    """The project name of a requirement string, or None for a direct reference (`name @ url`)."""
    if "@" in requirement.split(";")[0]:
        return None
    match = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", requirement)
    return match.group(1) if match else None


def _is_package_name(name):
    return bool(name) and bool(re.fullmatch(NAME, name, re.IGNORECASE))


def requirement_file_hits(text):
    """Lines of a requirements file that list vamscli or vams-mcp by name."""
    hits = []
    for line in text.splitlines():
        stripped = line.split("#", 1)[0].strip()
        if not stripped or stripped.startswith("-"):
            continue
        if _is_package_name(_requirement_name(stripped)):
            hits.append(line.strip())
    return hits


def conda_env_hits(text):
    """Items of a conda environment file (a top-level `dependencies:` list), its `pip:` list included,
    that name vamscli or vams-mcp: conda resolves a bare name from a channel, pip from an index."""
    if not re.search(r"^dependencies\s*:", text, re.MULTILINE):
        return []
    hits = []
    for line in text.splitlines():
        item = re.match(r"^\s*-\s*(\S.*?)\s*$", line)
        if item and _is_package_name(_requirement_name(item.group(1).strip("\"'"))):
            hits.append(line.strip())
    return hits


def pyproject_hits(text):
    """Requirements in a pyproject.toml that let an installer resolve vamscli or vams-mcp by name."""
    data = tomllib.loads(text)
    project = data.get("project", {})
    declared = list(project.get("dependencies", []))
    for extra in project.get("optional-dependencies", {}).values():
        declared.extend(extra)
    declared.extend(data.get("build-system", {}).get("requires", []))
    hits = [req for req in declared if _is_package_name(_requirement_name(req))]

    poetry = data.get("tool", {}).get("poetry", {})
    tables = [poetry.get("dependencies", {}), poetry.get("dev-dependencies", {})]
    tables += [group.get("dependencies", {}) for group in poetry.get("group", {}).values()]
    for table in tables:
        for name, spec in table.items():
            local = isinstance(spec, dict) and any(key in spec for key in ("path", "url", "git"))
            if _is_package_name(name) and not local:
                hits.append(f"{name} = {spec!r}")

    local_sources = {
        name.lower()
        for name, source in data.get("tool", {}).get("uv", {}).get("sources", {}).items()
        if isinstance(source, dict) and "path" in source and "://" not in str(source["path"])
    }
    for group in data.get("dependency-groups", {}).values():
        for req in group:
            name = _requirement_name(req) if isinstance(req, str) else None
            if _is_package_name(name) and name.lower() not in local_sources:
                hits.append(req)
    return hits


def setup_hits(text):
    """Requirement strings of a setup.py's `setup(...)` call that name vamscli or vams-mcp."""
    keywords = {"install_requires", "extras_require", "tests_require", "setup_requires"}
    hits = []
    for node in ast.walk(ast.parse(text)):
        if not isinstance(node, ast.Call):
            continue
        for keyword in node.keywords:
            if keyword.arg not in keywords:
                continue
            for value in ast.walk(keyword.value):
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    if _is_package_name(_requirement_name(value.value)):
                        hits.append(value.value)
    return hits


def _tracked_files():
    try:
        out = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "ls-files", "-z"],
            check=True,
            capture_output=True,
        ).stdout
        return [p for p in out.decode("utf-8").split("\0") if p]
    except (OSError, subprocess.CalledProcessError):
        skip = {".git", "node_modules", ".venv", "venv", "dist", "build", "__pycache__", "cdk.out"}
        return [
            p.relative_to(REPO_ROOT).as_posix()
            for p in REPO_ROOT.rglob("*")
            if p.is_file() and not skip.intersection(p.relative_to(REPO_ROOT).parts)
        ]


def _read_text(rel):
    path = REPO_ROOT / rel
    if Path(rel).suffix.lower() in BINARY_SUFFIXES or not path.is_file():
        return None
    data = path.read_bytes()
    if b"\0" in data[:8192]:
        return None
    return data.decode("utf-8", errors="replace")


def _scan():
    findings = []
    scanned = []
    for rel in _tracked_files():
        if rel in QUOTED_AS_TEST_DATA:
            continue
        text = _read_text(rel)
        if text is None:
            continue
        scanned.append(rel)
        found = by_name_installs(text) + list_form_installs(text)
        base = Path(rel).name
        if base.lower().endswith((".yml", ".yaml")):
            found += conda_env_hits(text)
        if REQUIREMENTS_FILE.search(rel):
            found += requirement_file_hits(text)
        if base == "pyproject.toml":
            found += pyproject_hits(text)
        if base == "setup.py":
            found += setup_hits(text)
        findings.extend(f"{rel}: {hit}" for hit in found)
    return scanned, findings


# --- controls: what the checks catch and what they let through ---------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "pip install vamscli\n",
        "run `pip install vams-mcp` first",
        'python -m pip install --upgrade "vamscli==2.7.0"',
        "pip3 install -U vams_mcp[remote]>=2.7",
        "uvx vams-mcp",
        "uvx --from vams-mcp vams-mcp",
        "uvx --from=vamscli vamscli --version",
        "uv tool install vamscli",
        "uv pip install requests vamscli",
        "pipx install vamscli",
        "RUN pip install --no-cache-dir \\\n    vamscli",
        "py -3.12 -m pip install vamscli",
        # Options between pip and its subcommand.
        "pip -q install vamscli",
        "python -m pip --disable-pip-version-check install vams-mcp",
        "pip --proxy http://proxy.example.com:8080 install vamscli",
        "python3.12 -m pip -v --no-input download vamscli",
        "pip.exe install vamscli",
        "C:\\venv\\Scripts\\pip.exe install vams-mcp",
        # A PowerShell line continuation.
        "pip install --upgrade `\n    vamscli",
        # uv run installs what --with names.
        "uv run --with vamscli vamscli --version",
        "uv run --with requests,vams-mcp python -c pass",
        "uv run --with=vamscli python -c pass",
        # Other installers.
        "easy_install vamscli",
        "pdm add vamscli",
        "poetry add vams-mcp",
        "conda install -c somechannel vamscli",
        # Spellings PEP 503 folds to vams-mcp.
        "pip install vams--mcp",
        "pip install vams_.mcp",
        "pip install VAMS.MCP",
    ],
)
def test_install_commands_by_name_are_caught(text):
    assert by_name_installs(text), text


@pytest.mark.parametrize(
    "text",
    [
        "pip install dist/vamscli-2.7.0-py3-none-any.whl",
        "pip install ../VamsCLI/dist/vamscli-*.whl dist/vams_mcp-*.whl",
        "pip install -e ../VamsCLI",
        "pip install -e <path-to-VAMS>/tools/VamsCLI",
        "pip install --no-cache-dir ./VamsCLI ./VamsMCP",
        "pip install vamscli-2.6.2-py3-none-any.whl",
        "pip install --upgrade path/to/vamscli-X.X.X-py3-none-any.whl",
        "pip -q install --upgrade --force-reinstall dist/vamscli-2.7.0-py3-none-any.whl",
        "pip --version",
        "pip uninstall vamscli",
        "pip install 'vamscli @ file:///opt/vams/vamscli-2.7.0-py3-none-any.whl'",
        "vamscli --version",
        "uv run vamscli --version",
        "uv run --with requests vamscli --version",
        "uvx --from uv==0.13.8 uv lock",
        "pipenv --version",
    ],
)
def test_installs_from_files_and_paths_pass(text):
    assert not by_name_installs(text), text


@pytest.mark.parametrize(
    "text",
    [
        'subprocess.run([sys.executable, "-m", "pip", "install", "vamscli"], check=True)',
        'RUN ["pip", "install", "--no-cache-dir", "vamscli"]',
        "args = ['/opt/venv/bin/pip3', 'install', '-U', 'vams-mcp==2.7.0']",
        'cmd = [\n    "uv",\n    "pip",\n    "install",\n    "vams_mcp",\n]',
    ],
)
def test_list_form_installs_by_name_are_caught(text):
    assert list_form_installs(text), text


@pytest.mark.parametrize(
    "text",
    [
        'subprocess.run(["vamscli", "--version"])',
        'RUN ["pip", "install", "/tmp/wheels/vamscli-2.7.0-py3-none-any.whl"]',
        '["pip", "install", "-e", "../VamsCLI"]',
        '["pip", "uninstall", "-y", "vamscli"]',
        '["install", "vamscli"]',
    ],
)
def test_list_form_installs_from_files_and_paths_pass(text):
    assert not list_form_installs(text), text


def test_requirement_and_package_files_are_checked():
    assert requirement_file_hits("requests>=2\nvamscli>=2.7  # the CLI\n") == [
        "vamscli>=2.7  # the CLI"
    ]
    assert requirement_file_hits("requests\nvams--mcp>=2.7\n") == ["vams--mcp>=2.7"]
    assert requirement_file_hits("-e ../VamsCLI\n./dist/vamscli-2.7.0-py3-none-any.whl\n") == []

    assert pyproject_hits('[project]\nname = "x"\ndependencies = ["mcp", "vamscli"]\n') == [
        "vamscli"
    ]
    assert pyproject_hits('[project]\nname = "x"\ndependencies = ["vams--mcp"]\n') == ["vams--mcp"]
    assert pyproject_hits(
        '[project]\nname = "x"\n[project.optional-dependencies]\ncli = ["vams-mcp>=2"]\n'
    ) == ["vams-mcp>=2"]
    assert pyproject_hits('[dependency-groups]\ncli = ["vamscli"]\n') == ["vamscli"]
    assert (
        pyproject_hits(
            '[dependency-groups]\ncli = ["vamscli"]\n'
            '[tool.uv.sources]\nvamscli = { path = "../VamsCLI", editable = true }\n'
        )
        == []
    )
    assert pyproject_hits(
        '[dependency-groups]\ncli = ["vamscli"]\n'
        '[tool.uv.sources]\nvamscli = { path = "https://pypi.org/simple/vamscli/" }\n'
    ) == ["vamscli"]
    assert (
        pyproject_hits('[project]\nname = "x"\ndependencies = ["vamscli @ file:///w.whl"]\n') == []
    )
    assert pyproject_hits('[tool.poetry.dependencies]\npython = "^3.12"\nvamscli = "^2.7"\n') == [
        "vamscli = '^2.7'"
    ]
    assert pyproject_hits(
        '[tool.poetry.group.dev.dependencies]\nvams-mcp = { version = "^2.7" }\n'
    ) == ["vams-mcp = {'version': '^2.7'}"]
    assert pyproject_hits('[tool.poetry.dependencies]\nvamscli = { path = "../VamsCLI" }\n') == []

    assert setup_hits('setup(name="x", install_requires=["click>=8", "vams-mcp>=2.7"])') == [
        "vams-mcp>=2.7"
    ]
    assert setup_hits('setup(name="vamscli", extras_require={"dev": ["pytest"]})') == []


def test_conda_environment_files_are_checked():
    env = (
        "name: vams\n"
        "dependencies:\n"
        "  - python=3.12\n"
        "  - pip\n"
        "  - pip:\n"
        "    - requests\n"
        "    - vamscli>=2.7\n"
        "  - nodejs\n"
    )
    assert conda_env_hits(env) == ["- vamscli>=2.7"]
    assert (
        conda_env_hits(env.replace("vamscli>=2.7", "./dist/vamscli-2.7.0-py3-none-any.whl")) == []
    )
    assert conda_env_hits("dependencies:\n  - python=3.12\n  - vams-mcp=2.7\n") == [
        "- vams-mcp=2.7"
    ]
    # A YAML file that is not a conda environment (no top-level dependencies list) is not read here.
    assert conda_env_hits("steps:\n  - vamscli\n") == []


# --- the guard ---------------------------------------------------------------------------------


def test_no_file_resolves_vamscli_or_vams_mcp_by_name():
    scanned, findings = _scan()
    # Control: the scan read the install pages and the package files it guards.
    for rel in (
        "documentation/docusaurus-site/docs/cli/installation.md",
        "documentation/docusaurus-site/docs/mcp/mcp-server.md",
        "tools/VamsMCP/README.md",
        "tools/VamsMCP/pyproject.toml",
        "tools/VamsCLI/pyproject.toml",
        "tools/VamsCLI/setup.py",
        "tools/ExternalIntegrations/isaacsim_vams_integration/requirements.txt",
    ):
        assert rel in scanned, rel
    assert findings == []
