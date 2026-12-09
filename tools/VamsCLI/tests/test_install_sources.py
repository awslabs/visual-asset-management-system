# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""vamscli and vams-mcp are installed from files built from this repository, never by name.

Neither package is published to a package index. The CLI and the MCP server are installed from the
wheels built from `tools/VamsCLI` and `tools/VamsMCP` (or from those directories in editable mode for
development), so no file in the repository may ask an installer to resolve either name from an index:

  * no install command (pip, uv, uvx, pipx, poetry) in any tracked file names `vamscli`, `vams-mcp`
    or `vams_mcp` as a bare requirement;
  * no requirements file lists either name;
  * no `pyproject.toml` declares either name in `[project] dependencies`, an optional-dependency
    extra or `[build-system] requires`, and a `[dependency-groups]` entry for one is allowed only
    when `[tool.uv.sources]` maps it to a local path;
  * no `setup.py` lists either name in its `setup(...)` requirements.

A wheel file, a directory, an editable path and a direct reference (`name @ url`) are not names, and
pass. Durable (root CLAUDE.md Rule 13): any of these can be written again.
"""

import ast
import re
import subprocess
import tomllib
from pathlib import Path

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

NAME = r"(?:vamscli|vams[-_.]mcp)"
# A bare requirement on one of the names: optional extras and an optional version specifier.
SPECIFIER = r"\s*(?:===|==|~=|!=|<=|>=|<|>)\s*[^\s,;]*"
BARE_REQUIREMENT = re.compile(
    rf"^{NAME}(?:\[[^\]]*\])?(?:{SPECIFIER}(?:\s*,{SPECIFIER})*)?$",
    re.IGNORECASE,
)
# An installer verb; the text after it up to the end of the command is checked token by token.
INSTALL_COMMAND = re.compile(
    r"(?:"
    r"\b(?:pip(?:3(?:\.\d+)?)?|python(?:3(?:\.\d+)?)?\s+-m\s+pip|py(?:\s+-3(?:\.\d+)?)?\s+-m\s+pip)"
    r"\s+(?:install|download|wheel)"
    r"|\buv\s+(?:pip\s+install|add|tool\s+(?:install|run))"
    r"|\buvx"
    r"|\bpipx\s+(?:install|run|inject)"
    r"|\bpoetry\s+add"
    r")\b([^`;&|\n#]*)",
    re.IGNORECASE,
)
REQUIREMENTS_FILE = re.compile(
    r"(?:^|/)(?:[^/]*requirements[^/]*\.(?:txt|in)|constraints[^/]*\.txt|(?!MANIFEST\.in$)[^/]+\.in)$",
    re.IGNORECASE,
)


def _token_is_bare_name(tokens, index):
    token = tokens[index].strip("\"'").rstrip(".,:)")
    if "@" in token:
        return False  # `name@url`: a direct reference
    if index + 1 < len(tokens) and tokens[index + 1].startswith("@"):
        return False  # `name @ url`
    return bool(BARE_REQUIREMENT.match(token))


def by_name_installs(text):
    """The install commands in `text` that name vamscli or vams-mcp as a bare requirement."""
    joined = re.sub(r"\\\r?\n", " ", text)  # shell line continuations
    hits = []
    for match in INSTALL_COMMAND.finditer(joined):
        tokens = match.group(1).split()
        if any(_token_is_bare_name(tokens, i) for i in range(len(tokens))):
            hits.append(match.group(0).strip())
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


def pyproject_hits(text):
    """Requirements in a pyproject.toml that let an installer resolve vamscli or vams-mcp by name."""
    data = tomllib.loads(text)
    project = data.get("project", {})
    declared = list(project.get("dependencies", []))
    for extra in project.get("optional-dependencies", {}).values():
        declared.extend(extra)
    declared.extend(data.get("build-system", {}).get("requires", []))
    hits = [req for req in declared if _is_package_name(_requirement_name(req))]

    local_sources = {
        name.lower()
        for name, source in data.get("tool", {}).get("uv", {}).get("sources", {}).items()
        if isinstance(source, dict) and "path" in source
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
        found = by_name_installs(text)
        base = Path(rel).name
        if REQUIREMENTS_FILE.search(rel):
            found += requirement_file_hits(text)
        if base == "pyproject.toml":
            found += pyproject_hits(text)
        if base == "setup.py":
            found += setup_hits(text)
        findings.extend(f"{rel}: {hit}" for hit in found)
    return scanned, findings


# --- controls: what the checks catch and what they let through ---------------------------------


def test_install_commands_by_name_are_caught():
    for text in (
        "pip install vamscli\n",
        "run `pip install vams-mcp` first",
        'python -m pip install --upgrade "vamscli==2.7.0"',
        "pip3 install -U vams_mcp[remote]>=2.7",
        "uvx vams-mcp",
        "uvx --from vams-mcp vams-mcp",
        "uv tool install vamscli",
        "uv pip install requests vamscli",
        "pipx install vamscli",
        "RUN pip install --no-cache-dir \\\n    vamscli",
        "py -3.12 -m pip install vamscli",
    ):
        assert by_name_installs(text), text


def test_installs_from_files_and_paths_pass():
    for text in (
        "pip install dist/vamscli-2.7.0-py3-none-any.whl",
        "pip install ../VamsCLI/dist/vamscli-*.whl dist/vams_mcp-*.whl",
        "pip install -e ../VamsCLI",
        "pip install -e <path-to-VAMS>/tools/VamsCLI",
        "pip install --no-cache-dir ./VamsCLI ./VamsMCP",
        "pip install vamscli-2.6.2-py3-none-any.whl",
        "pip install --upgrade path/to/vamscli-X.X.X-py3-none-any.whl",
        "pip uninstall vamscli",
        "pip install 'vamscli @ file:///opt/vams/vamscli-2.7.0-py3-none-any.whl'",
        "vamscli --version",
    ):
        assert not by_name_installs(text), text


def test_requirement_and_package_files_are_checked():
    assert requirement_file_hits("requests>=2\nvamscli>=2.7  # the CLI\n") == [
        "vamscli>=2.7  # the CLI"
    ]
    assert requirement_file_hits("-e ../VamsCLI\n./dist/vamscli-2.7.0-py3-none-any.whl\n") == []

    assert pyproject_hits('[project]\nname = "x"\ndependencies = ["mcp", "vamscli"]\n') == [
        "vamscli"
    ]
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
    assert (
        pyproject_hits('[project]\nname = "x"\ndependencies = ["vamscli @ file:///w.whl"]\n') == []
    )

    assert setup_hits('setup(name="x", install_requires=["click>=8", "vams-mcp>=2.7"])') == [
        "vams-mcp>=2.7"
    ]
    assert setup_hits('setup(name="vamscli", extras_require={"dev": ["pytest"]})') == []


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
