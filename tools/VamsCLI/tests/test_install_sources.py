# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""vamscli and vams-mcp are installed from files built from this repository, never by name.

Neither package is published to a package index. The CLI and the MCP server are installed from the
wheels built from `tools/VamsCLI` and `tools/VamsMCP` (or from those directories in editable mode for
development), so no file in the repository may ask an installer to resolve either name from an index.
The guard reads every tracked text file and fails on:

  * an install command that names `vamscli` or `vams-mcp` (any spelling PEP 503 folds to it, such as
    `vams_mcp` or `vams--mcp`) as a bare requirement, with or without a version (`vams-mcp==2.7.0`,
    `vams-mcp@latest`, `vamscli@^2.7`): `pip`, `pip3`, `pip3.12`, `pip-3.12` or `pip.exe` with
    `install`, `download` or `wheel`, options between `pip` and the subcommand included
    (`pip -q install`, `python -m pip --disable-pip-version-check install`), `uv pip install`,
    `uv add`, `uv tool install` / `uv tool run`, `uv run --with`, `uvx`, `pipx install` / `run` /
    `inject`, `pipenv install`, `poetry add`, `pdm add`, `easy_install`, and `conda` / `mamba` /
    `micromamba install` or `create`. A command continued over lines with a shell `\\` (comment-only
    lines between included) or a PowerShell backtick counts as one line, and Markdown emphasis or
    link text around a name (`**...**`, `[...](url)`) does not hide it;
  * the same commands written as a list or tuple of strings (`["pip", "install", ...]`, as in a
    Dockerfile exec form or a `subprocess` call);
  * an MCP host configuration whose `command` runs such an installer (`uvx`, `pipx`, `uv`, ...) with
    `args` that name either package (JSON, YAML or TOML: `{"command": "uvx", "args": ["vams-mcp"]}`);
  * a requirements file (a `requirements*.txt` / `.in` name, any `.txt` / `.in` in a `requirements/`
    directory, `constraints*.txt`, any other `.in`), or a conda environment file (its `pip:` list
    included), that lists either name;
  * a `pyproject.toml` that declares either name in `[project] dependencies`, an optional-dependency
    extra, `[build-system] requires` or a Poetry dependency table; a `[dependency-groups]` or
    `[tool.uv] dev-dependencies` entry is allowed only when `[tool.uv.sources]` maps the name to a
    local path;
  * a `setup.py` whose `setup(...)` call lists either name in a requirement keyword, and a `setup.cfg`
    whose `[options]` `install_requires` / `setup_requires` / `tests_require` or
    `[options.extras_require]` lists it.

A wheel file, a directory, an editable path and a direct reference (`name @ <url>`, a `file:` or
`git+` reference) are not names, and pass. Not checked: a command or requirement assembled at run time
(a variable such as `setup(install_requires=REQUIRES)`, string concatenation); a command split over
lines any other way (a YAML folded or literal block); and other dependency files and installer front
ends: a `Pipfile`, dependency files with other names (`deps.txt`), tox `deps`, nox `session.install(...)`,
`actions/setup-python`'s `pip-install`, and `[tool.pdm.dev-dependencies]`. Durable (root CLAUDE.md
Rule 13): any of these can be written again.
"""

import ast
import configparser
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
PIP = r"pip(?:-?3(?:\.\d+)?)?(?:\.exe)?"
INSTALL_COMMAND = re.compile(
    r"(?:"
    rf"\b{PIP}(?=\s){PIP_OPTIONS}\s+(?:install|download|wheel)"
    r"|\buv(?:\s+-\S+)*\s+(?:pip\s+install|add|tool\s+(?:install|run))"
    r"|\buvx"
    r"|\bpipx\s+(?:install|run|inject)"
    r"|\bpipenv\s+install"
    r"|\b(?:poetry|pdm)\s+add"
    r"|\beasy_install"
    r"|\b(?:conda|mamba|micromamba)\s+(?:install|create)"
    r")\b([^`;&|\n#]*)",
    re.IGNORECASE,
)
# conda options whose value is an environment name or path, not a package.
CONDA_VALUE_OPTIONS = {"-n", "--name", "-p", "--prefix"}
# `uv run` installs only what `--with` names; the rest of the line is the command it runs.
UV_RUN = re.compile(r"\buv(?:\s+-\S+)*\s+run\b([^`;&|\n#]*)", re.IGNORECASE)
# A list or tuple of strings (`["pip", "install", ...]`): the quoted items of one bracketed span.
LIST_SPAN = re.compile(r"\[([^\[\]]*)\]|\(([^()]*)\)")
QUOTED_ITEM = re.compile(r"\"([^\"\\\n]*)\"|'([^'\\\n]*)'")
# An MCP host configuration: a `command` and an `args` list in one object (JSON, TOML or inline YAML),
# in either order, with at most one nested object (an `env` block) between them.
_BETWEEN = r"(?:[^{}\[\]]|\{[^{}]*\})*?"
_COMMAND = r"[\"']?command[\"']?\s*[:=]\s*[\"']?(?P<command>[^\s\"',}]+)[\"']?"
_ARGS = r"[\"']?args[\"']?\s*[:=]\s*\[(?P<args>[^\[\]]*)\]"
HOST_CONFIGS = (
    re.compile(rf"{_COMMAND}{_BETWEEN}{_ARGS}"),
    re.compile(rf"{_ARGS}{_BETWEEN}{_COMMAND}"),
)
# The block form of YAML: `command: uvx` and, at the same indent, `args:` with `- item` lines.
YAML_COMMAND = re.compile(
    r"^(?P<indent>[ \t]*)(?:-[ \t]+)?command:[ \t]*[\"']?(?P<command>[^\s\"'#]+)"
)
REQUIREMENTS_FILE = re.compile(
    r"(?:^|/)(?:[^/]*requirements[^/]*\.(?:txt|in)|requirements/[^/]+\.(?:txt|in)"
    r"|constraints[^/]*\.txt|(?!MANIFEST\.in$)[^/]+\.in)$",
    re.IGNORECASE,
)


def _is_direct_reference(target):
    """Whether the text after `@` in `name@target` is a URL or a `file:` / `git+` reference; anything
    else (`latest`, `2.7.0`, `^2.7`) asks for a version by name."""
    target = target.strip().strip("\"'")
    return "://" in target or target.lower().startswith(("file:", "git+"))


def _bare_name(token):
    """Whether one token is a bare requirement on vamscli or vams-mcp (a `name@version` included)."""
    token = token.strip("\"'").split("](", 1)[0].strip("*").rstrip(".,:)*")
    if "@" in token:
        name, target = token.split("@", 1)
        if _is_direct_reference(target):
            return False
        token = name
    return bool(BARE_REQUIREMENT.match(token))


def _token_is_bare_name(tokens, index):
    token = tokens[index].strip("\"'")
    if token.startswith("-") and "=" in token:
        # `--with=vamscli` / `--from=vams-mcp`: the value after `=`.
        return any(_bare_name(part) for part in token.split("=", 1)[1].split(","))
    if (
        index + 2 < len(tokens)
        and tokens[index + 1] == "@"
        and _is_direct_reference(tokens[index + 2])
    ):
        return False  # `name @ <url>`
    if index + 1 < len(tokens) and tokens[index + 1].startswith("@") and len(tokens[index + 1]) > 1:
        if _is_direct_reference(tokens[index + 1][1:]):
            return False  # `name @<url>`
    return _bare_name(token)


def _joined(text):
    """`text` with shell (`\\`, comment-only lines after it included) and PowerShell (`` ` ``) line
    continuations joined into one line."""
    text = re.sub(r"\\\r?\n(?:[ \t]*#[^\n]*\r?\n)*", " ", text)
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
        if re.match(r"(?:conda|mamba|micromamba)\b", match.group(0), re.IGNORECASE):
            # `conda create -n vamscli ...` names an environment, not a package.
            tokens = [
                t
                for i, t in enumerate(tokens)
                if i == 0 or tokens[i - 1] not in CONDA_VALUE_OPTIONS
            ]
        if any(_token_is_bare_name(tokens, i) for i in range(len(tokens))):
            hits.append(match.group(0).strip())
    for match in UV_RUN.finditer(joined):
        withs = _uv_run_withs(match.group(1))
        if any(_token_is_bare_name(withs, i) for i in range(len(withs))):
            hits.append(match.group(0).strip())
    return hits


def list_form_installs(text):
    """Lists or tuples of strings that run an installer on vamscli or vams-mcp by name."""
    hits = []
    for span in LIST_SPAN.finditer(text):
        items = [a or b for a, b in QUOTED_ITEM.findall(span.group(1) or span.group(2) or "")]
        # The quoted items read as one command line, the way the program runs them.
        if len(items) > 1 and by_name_installs(" ".join(item.replace("\n", " ") for item in items)):
            hits.append(" ".join(span.group(0).split())[:200])
    return hits


def _yaml_block_args(lines, start, indent):
    """The `args:` items of a YAML block whose `command:` line is `lines[start]`, at `indent`."""
    args = []
    i = start + 1
    while i < len(lines):
        line = lines[i]
        if not line.strip() or line.lstrip().startswith("#"):
            i += 1
            continue
        if len(line) - len(line.lstrip()) < indent:
            break
        found = re.match(r"^[ \t]*args:[ \t]*(.*)$", line)
        if found and len(line) - len(line.lstrip()) == indent:
            inline = found.group(1).strip()
            if inline.startswith("["):
                return [
                    a or b or c
                    for a, b, c in re.findall(r"\"([^\"]*)\"|'([^']*)'|([^\s,\[\]]+)", inline)
                ]
            i += 1
            while i < len(lines):
                item = re.match(r"^[ \t]*-[ \t]*[\"']?([^\"'#\n]*?)[\"']?[ \t]*$", lines[i])
                if not item or len(lines[i]) - len(lines[i].lstrip()) <= indent:
                    break
                args.append(item.group(1))
                i += 1
            return args
        i += 1
    return args


def host_config_installs(text):
    """MCP host configurations whose `command` is an installer and whose `args` name vamscli or
    vams-mcp, read the way the host runs them: the command followed by its arguments."""
    hits = []
    for pattern in HOST_CONFIGS:
        for match in pattern.finditer(text):
            args = [a or b for a, b in QUOTED_ITEM.findall(match.group("args"))]
            line = " ".join([match.group("command")] + args)
            if by_name_installs(line):
                hits.append(line[:200])
    lines = text.splitlines()
    for number, line in enumerate(lines):
        found = YAML_COMMAND.match(line)
        if not found:
            continue
        indent = len(found.group("indent")) + (
            len(line.lstrip()) - len(line.lstrip().lstrip("-").lstrip())
        )
        args = _yaml_block_args(lines, number, indent)
        command = " ".join([found.group("command")] + args)
        if args and by_name_installs(command):
            hits.append(command[:200])
    return list(dict.fromkeys(hits))


def _requirement_name(requirement):
    """The project name of a requirement string, or None for a direct reference (`name @ <url>`)."""
    head = requirement.split(";")[0]
    if "@" in head and _is_direct_reference(head.split("@", 1)[1]):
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
    uv_groups = list(data.get("dependency-groups", {}).values())
    uv_groups.append(data.get("tool", {}).get("uv", {}).get("dev-dependencies", []))
    for group in uv_groups:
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


def setup_cfg_hits(text):
    """Requirements in a setup.cfg's `[options]` keys and `[options.extras_require]` that name vamscli
    or vams-mcp."""
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(text)
    values = []
    if parser.has_section("options"):
        for key in ("install_requires", "setup_requires", "tests_require"):
            values.append(parser.get("options", key, fallback=""))
    if parser.has_section("options.extras_require"):
        values.extend(value for _, value in parser.items("options.extras_require"))
    hits = []
    for value in values:
        for req in re.split(r"[\n;]", value):
            if _is_package_name(_requirement_name(req.strip())):
                hits.append(req.strip())
    return hits


def _tracked_files(root):
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z"],
            check=True,
            capture_output=True,
        ).stdout
        return [p for p in out.decode("utf-8").split("\0") if p]
    except (OSError, subprocess.CalledProcessError):
        skip = {".git", "node_modules", ".venv", "venv", "dist", "build", "__pycache__", "cdk.out"}
        return [
            p.relative_to(root).as_posix()
            for p in root.rglob("*")
            if p.is_file() and not skip.intersection(p.relative_to(root).parts)
        ]


def _read_text(root, rel):
    path = root / rel
    if Path(rel).suffix.lower() in BINARY_SUFFIXES or not path.is_file():
        return None
    data = path.read_bytes()
    if b"\0" in data[:8192]:
        return None
    return data.decode("utf-8", errors="replace")


def _scan(root=REPO_ROOT, files=None):
    """Every finding in `files` under `root` (the repository's tracked files by default)."""
    findings = []
    scanned = []
    for rel in _tracked_files(root) if files is None else files:
        if rel in QUOTED_AS_TEST_DATA:
            continue
        text = _read_text(root, rel)
        if text is None:
            continue
        scanned.append(rel)
        if not re.search(NAME, text, re.IGNORECASE):
            continue  # every finding names one of the packages
        found = by_name_installs(text) + list_form_installs(text) + host_config_installs(text)
        base = Path(rel).name
        if base.lower().endswith((".yml", ".yaml")):
            found += conda_env_hits(text)
        if REQUIREMENTS_FILE.search(rel):
            found += requirement_file_hits(text)
        if base == "pyproject.toml":
            found += pyproject_hits(text)
        if base == "setup.py":
            found += setup_hits(text)
        if base == "setup.cfg":
            found += setup_cfg_hits(text)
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
        # A version after `@` is still a request by name.
        "uvx vams-mcp@latest",
        "uvx vamscli@2.7.0 --version",
        "uv tool install vams-mcp@2.7.0",
        "poetry add vamscli@^2.7",
        # More installer spellings.
        "pipenv install vamscli",
        "conda create -n vams python=3.12 vamscli",
        "pip-3.12 install vamscli",
        "pip-3 install vams-mcp",
        # Markdown around the name, and a comment line inside a continued command.
        "[pip install vamscli](https://example.com)",
        "**pip install vamscli**",
        "RUN pip install --no-cache-dir \\\n    # the CLI\n    vamscli\n",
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
        "pip install vamscli@file:///opt/w/vamscli-2.7.0-py3-none-any.whl",
        "pip install vams-mcp@git+https://example.com/vams.git",
        "pip install 'vamscli @ https://example.com/vamscli-2.7.0-py3-none-any.whl'",
        "conda create -n vamscli python=3.12",
        "conda create --name vams-mcp python=3.12 pip",
        "pipenv install ./tools/VamsCLI",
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
        'subprocess.check_call(("pip", "install", "vamscli"))',
        'subprocess.run(("uvx", "vams-mcp@latest"))',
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


@pytest.mark.parametrize(
    "text",
    [
        '{"mcpServers": {"vams": {"command": "uvx", "args": ["vams-mcp"]}}}',
        '{"command": "pipx", "args": ["run", "vams-mcp"]}',
        '{"args": ["vams-mcp@latest"], "env": {"VAMS_PROFILE": "default"}, "command": "uvx"}',
        '{"command": "uvx", "env": {"VAMS_PROFILE": "x"}, "args": ["--from", "vamscli", "vamscli"]}',
        '[mcp_servers.vams]\ncommand = "uvx"\nargs = ["vams-mcp"]\n',
        "servers:\n  vams:\n    command: uvx\n    args:\n      - vams-mcp\n",
        "servers:\n  - command: pipx\n    args: [run, vams-mcp]\n",
    ],
)
def test_mcp_host_configurations_by_name_are_caught(text):
    assert host_config_installs(text), text


@pytest.mark.parametrize(
    "text",
    [
        '{"command": "/home/you/vams/tools/VamsMCP/.venv/bin/vams-mcp", "args": []}',
        '{"command": "vams-mcp", "args": ["--transport", "stdio"]}',
        '{"command": "uvx", "args": ["--from", "./tools/VamsMCP/dist/vams_mcp-2.7.0-py3-none-any.whl", "x"]}',
        "servers:\n  vams:\n    command: vams-mcp\n    args:\n      - --verbose\n",
    ],
)
def test_mcp_host_configurations_from_files_pass(text):
    assert not host_config_installs(text), text


def test_more_dependency_files_are_checked():
    assert REQUIREMENTS_FILE.search("tools/x/requirements/base.txt")
    assert REQUIREMENTS_FILE.search("tools/x/requirements/dev.in")
    assert pyproject_hits('[tool.uv]\ndev-dependencies = ["vamscli"]\n') == ["vamscli"]
    assert (
        pyproject_hits(
            '[tool.uv]\ndev-dependencies = ["vamscli"]\n'
            '[tool.uv.sources]\nvamscli = { path = "../VamsCLI" }\n'
        )
        == []
    )
    assert setup_cfg_hits("[options]\ninstall_requires =\n    click>=8\n    vamscli>=2.7\n") == [
        "vamscli>=2.7"
    ]
    assert setup_cfg_hits("[options.extras_require]\nmcp = vams-mcp\n") == ["vams-mcp"]
    assert setup_cfg_hits("[metadata]\nname = vamscli\n[options]\ninstall_requires = click\n") == []
    assert requirement_file_hits("vamscli@2.7.0\n") == ["vamscli@2.7.0"]
    assert requirement_file_hits("vamscli @ file:///opt/w/vamscli-2.7.0-py3-none-any.whl\n") == []


# One planted file per kind of check, and what the scan must report for it.
PLANTED = {
    "docs/install.md": ("Run `pip install vamscli`.\n", "pip install vamscli"),
    "tools/x/requirements.txt": ("requests\nvamscli>=2.7\n", "vamscli>=2.7"),
    "tools/x/requirements/base.txt": ("vams-mcp\n", "vams-mcp"),
    "tools/x/pyproject.toml": ('[project]\nname = "x"\ndependencies = ["vamscli"]\n', "vamscli"),
    "tools/x/setup.py": ('setup(name="x", install_requires=["vams-mcp"])\n', "vams-mcp"),
    "tools/x/setup.cfg": ("[options]\ninstall_requires =\n    vamscli\n", "vamscli"),
    "tools/x/environment.yml": ("dependencies:\n  - pip:\n    - vamscli\n", "- vamscli"),
    "tools/x/mcp.json": ('{"command": "uvx", "args": ["vams-mcp"]}\n', "uvx vams-mcp"),
    "tools/x/run.py": (
        'subprocess.run(["pip", "install", "vamscli"])\n',
        '["pip", "install", "vamscli"]',
    ),
}


def test_the_scan_runs_every_check_on_its_files(tmp_path):
    for rel, (text, _) in PLANTED.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    (tmp_path / "docs/clean.md").write_text("pip install dist/vamscli-2.7.0-py3-none-any.whl\n")

    scanned, findings = _scan(root=tmp_path, files=[*PLANTED, "docs/clean.md"])
    assert sorted(scanned) == sorted([*PLANTED, "docs/clean.md"])
    for rel, (_, expected) in PLANTED.items():
        assert [f for f in findings if f.startswith(f"{rel}: ") and expected in f], (rel, findings)
    assert not [f for f in findings if f.startswith("docs/clean.md: ")]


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
