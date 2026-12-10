# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""vamscli and vams-mcp are installed from files built from this repository, never by name.

Neither package is published to a package index. The CLI and the MCP server are installed from the
wheels built from `tools/VamsCLI` and `tools/VamsMCP` (or from those directories in editable mode for
development), so no file in the repository may ask an installer to resolve either name from an index.
The guard reads every tracked text file (UTF-8, with or without a byte-order mark) and fails on the
forms listed below. It is a text scan of those shapes, not a parser for every installer or file
format, so it is not exhaustive: a listed command or file written another way can still pass, and so
can a form nobody has listed. New or changed install text (documentation, scripts, CI, host
configurations, dependency files) still needs a human read for an install by name. It fails on:

  * an install command that names `vamscli` or `vams-mcp` (any spelling PEP 503 folds to it, such as
    `vams_mcp` or `vams--mcp`) as a bare requirement, with or without extras or a version
    (`vams-mcp[remote]`, `vams-mcp==2.7.0`, `vamscli(>=2.7)`, `vams-mcp@latest`, `vamscli@^2.7`,
    conda's `vamscli=2.7.0` and `conda-forge::vamscli`). The installers: `pip`, `pip2`, `pip3`,
    `pip3.12`, `pip-3.12` or `pip.exe` with `install`, `download` or `wheel` (`python -m pip` and
    `python -mpip` included, options between `pip` and the subcommand included); `uv pip install`,
    `uv add`, `uv run --with` / `-w`, `uv tool install` / `run` / `upgrade` and `uvx`, global options
    with or without a value included (`uv --directory tools/VamsMCP add vamscli`, `uv.exe`);
    `pipx install` / `run` / `inject`, `pipenv install`, `poetry add`, `pdm add`, `easy_install`, and
    `conda` / `mamba` / `micromamba install` or `create`. Also `pip install --group <name>` (or
    `uv pip install --group`) when a `[dependency-groups]` group of that name in one of the
    repository's `pyproject.toml` files lists either package: pip reads the group but not
    `[tool.uv.sources]`, so it resolves the entry by name;
  * only what the installer resolves counts: for `uvx`, `uv tool run` and `pipx run`, the package it
    runs (or the `--from` / `--spec` / `--with` value), not the command after `--from` or its
    arguments; for `pipx inject`, the packages after its first argument (the app); never the value of
    an option such as `-e`, `-r`, `-c`, `--target`, `--find-links` or conda's `-n` / `--name`; and
    nothing in a `pip` or `uv pip` command with `--no-index` (it then reads only `--find-links`);
  * the command may be continued over lines with a shell `\\` (comment-only lines between included)
    or a PowerShell backtick after a space, and the name may carry quoting, Markdown or punctuation
    around it: `os.system("pip install vamscli")`, `"pip install vamscli",` in JSON,
    `Run 'pip install vams-mcp'.`, `**...**`, `[vamscli](url)`, a JSON or source `\\n` / `\\"` escape;
  * the same commands written as a list or tuple of strings, where any other item reads as a
    placeholder and an inner list is read in place (`["pip", "install", "vams-mcp[remote]"]`,
    `(sys.executable, "-m", "pip", "install", "--target", str(t), "vamscli")`,
    `execFileSync("uvx", ["vams-mcp"])`);
  * an MCP host configuration whose `command` (or Goose's `cmd`) runs such an installer with `args`
    that name either package, read as the command line the host runs: JSON or TOML with the two keys
    in either order and other values between them (`"autoApprove": []`, an `env` object), and YAML
    with `args:` before or after `command:`, inline (`[run, vams-mcp]`) or as `- item` lines at the
    same indent as `args:` or deeper, comments after an item included;
  * a requirements file (a `requirements*.txt` / `.in` name, any `.txt` / `.in` in a `requirements/`
    directory, `constraints*.txt`, any other `.in`), a conda environment file (a block or inline
    `dependencies` list, its `pip:` list included) or a PEP 723 inline script block
    (`# /// script` ... `# ///` in a `.py` file) that lists either name;
  * a `pyproject.toml` that declares either name in `[project] dependencies`, an optional-dependency
    extra, `[build-system] requires` or a Poetry dependency table; a `[dependency-groups]` or
    `[tool.uv] dev-dependencies` entry is allowed only when `[tool.uv.sources]` maps the name to a
    local path or the uv workspace;
  * a `setup.py` whose `setup(...)` call lists either name in a requirement keyword (each line of a
    multi-line string read on its own; the keys of `extras_require` are extra names, not
    requirements), and a `setup.cfg` whose `[options]` `install_requires` / `setup_requires` /
    `tests_require` or `[options.extras_require]` lists it.

A wheel file, a directory, an editable path and a direct reference (`name @ <url>`, a `file:` or
`git+` reference) are not names, and pass. Not checked: the list below names known gaps only, as
examples, and is not a full list of what the guard misses (durable, root CLAUDE.md Rule 13: any of
these can be written again):

  * a command or requirement assembled at run time: a variable (`setup(install_requires=REQUIRES)`,
    `$(PIP) install vamscli`, `"${PIP}" install vamscli`), string concatenation, a heredoc or pipe into
    `pip install -r /dev/stdin`, or a requirements file a script writes;
  * a command split any other way: a YAML folded or literal block scalar, a cmd.exe `^` continuation,
    a PowerShell backtick with no space before it, or the name in a code span of its own;
  * a name broken up by quoting or markup inside it: shell quoting (`"vams"-mcp`, `vams''cli`,
    `$'vamscli'`, `vams\\-mcp`), an HTML entity (`vams&#45;mcp`), or Markdown emphasis or escapes
    (`_vamscli_`, `vams\\_mcp`);
  * other dependency files and front ends: a `Pipfile`, dependency files with other names
    (`deps.txt`, `requirements.lock`), tox `deps`, nox `session.install(...)`, pre-commit
    `additional_dependencies`, Hatch environments, `[tool.pdm.dev-dependencies]`,
    `actions/setup-python`'s `pip-install`, a devcontainer feature's `package`, `mcp dev --with`,
    `rye add`, `pixi add`, `poetry self add` and `pipx runpip`;
  * other host-configuration shapes: Zed's `"command": {"path": "uvx", "args": [...]}` and a command
    given as a list (`command: ["uvx"]`);
  * a file in UTF-16 (read as binary and skipped), and the files in `QUOTED_AS_TEST_DATA`.

Prose after a command on the same line is read as part of it, so `pip install -e tools/VamsCLI and
then vamscli --version` is flagged (an error in the safe direction).
"""

import ast
import configparser
import functools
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
# A bare requirement on one of the names: optional extras (an unclosed bracket included, for
# `"vams-mcp[remote, dev]"` split at the space) and an optional version specifier, in parentheses or not.
SPECIFIER = r"\s*(?:===|==|~=|!=|<=|>=|<|>)\s*[^\s,;]*"
BARE_REQUIREMENT = re.compile(
    rf"^{NAME}(?:\[[^\]]*\]?)?(?:\s*\(?{SPECIFIER}(?:\s*,{SPECIFIER})*\)?)?$",
    re.IGNORECASE,
)
# Options between `pip` and its subcommand, each with an optional value (`-q`,
# `--disable-pip-version-check`, `--proxy http://host:8080`).
PIP_OPTIONS = r"(?:\s+-\S+(?:\s+(?!-|install\b|download\b|wheel\b)[^\s`;&|]+)?)*"
PIP = r"pip(?:-?\d+(?:\.\d+)?)?(?:\.exe)?"
# uv and its global options, each with an optional value (`uv --directory tools/VamsMCP add ...`).
UV = r"\buv(?:\.exe)?(?=\s)(?:\s+-\S+(?:\s+(?!-|pip\b|add\b|run\b|tool\b)[^\s`;&|]+)?)*"
# An installer verb; the text after it up to the end of the command is read word by word.
INSTALL_COMMAND = re.compile(
    r"(?:"
    rf"(?:\b|(?<=-m)){PIP}(?=\s){PIP_OPTIONS}\s+(?:install|download|wheel)"
    rf"|{UV}\s+(?:pip\s+install|add|run|tool(?:\s+-\S+)*\s+(?:install|run|upgrade))"
    r"|\buvx(?:\.exe)?"
    r"|\bpipx\s+(?:install|run|inject)"
    r"|\bpipenv\s+install"
    r"|\b(?:poetry|pdm)\s+add"
    r"|\beasy_install"
    r"|\b(?:conda|mamba|micromamba)\s+(?:install|create)"
    r")\b([^`;&|\n#]*)",
    re.IGNORECASE,
)
# Options whose value is a requirement the installer resolves (`-w` is uv's short `--with`).
REQUIREMENT_OPTIONS = {"--from", "--spec", "--with"}
# Options whose next word is a value (a path, a URL, an index, a version, an environment name).
VALUE_OPTIONS = {
    # pip, uv pip
    "-e",
    "--editable",
    "-r",
    "--requirement",
    "-c",
    "--constraint",
    "-t",
    "--target",
    "--prefix",
    "--root",
    "--src",
    "-d",
    "--dest",
    "-w",
    "--wheel-dir",
    "-f",
    "--find-links",
    "-i",
    "--index-url",
    "--extra-index-url",
    "--trusted-host",
    "--proxy",
    "--cache-dir",
    "--log",
    "--report",
    "--platform",
    "--python-version",
    "--implementation",
    "--abi",
    "--progress-bar",
    "--upgrade-strategy",
    "--group",
    "-C",
    "--config-settings",
    # uv, uvx, pipx, poetry, pdm
    "--python",
    "-p",
    "--directory",
    "--project",
    "--index",
    "--default-index",
    "--with-editable",
    "--with-requirements",
    "--index-strategy",
    "--resolution",
    "--prerelease",
    "--exclude-newer",
    "--extra",
    "--optional",
    "--suffix",
    "--pip-args",
    "-G",
    "--source",
    # conda
    "-n",
    "--name",
    "--channel",
}
# The `[`/`(` spans read as lists or tuples are at most this long; longer ones are skipped.
MAX_SPAN = 4000
# An MCP host configuration: a `command` and an `args` list in one object (JSON, TOML or inline YAML),
# in either order, with quoted strings, lists and one level of nested object between them.
_QUOTED = r"\"(?:[^\"\\\n]|\\.)*\"|'[^'\n]*'"
_LIST = r"\[(?:" + _QUOTED + r"|[^\[\]\"'])*\]"
_OBJECT = r"\{(?:" + _QUOTED + r"|[^{}\"'])*\}"
_BETWEEN = r"(?:" + _QUOTED + "|" + _LIST + "|" + _OBJECT + r"|[^{}\[\]\"'])*?"
_COMMAND = (
    r"(?<![\w-])[\"']?(?:command|cmd)[\"']?\s*[:=]\s*[\"']?(?P<command>[^\s\"',{}\[\]]+)[\"']?"
)
_ARGS = r"(?<![\w-])[\"']?args[\"']?\s*[:=]\s*\[(?P<args>(?:" + _QUOTED + r"|[^\[\]\"'])*)\]"
HOST_CONFIGS = (
    re.compile(_COMMAND + _BETWEEN + _ARGS),
    re.compile(_ARGS + _BETWEEN + _COMMAND),
)
QUOTED_ITEM = re.compile(r"\"((?:[^\"\\\n]|\\.)*)\"|'([^'\n]*)'")
# One YAML line: indentation, an optional `- `, and an optional `key: value`.
YAML_LINE = re.compile(r"^([ \t]*)(-[ \t]+)?(?:([\w.-]+)[ \t]*:(?:[ \t]+|$)(.*))?")
REQUIREMENTS_FILE = re.compile(
    r"(?:^|/)(?:[^/]*requirements[^/]*\.(?:txt|in)|requirements/[^/]+\.(?:txt|in)"
    r"|constraints[^/]*\.txt|(?!MANIFEST\.in$)[^/]+\.in)$",
    re.IGNORECASE,
)
# A PEP 723 inline script metadata block.
SCRIPT_BLOCK = re.compile(
    r"^# /// script[ \t]*$((?:\n#(?:[ \t].*)?)*?)\n# ///[ \t]*$", re.MULTILINE
)


def _is_direct_reference(target):
    """Whether the text after `@` in `name@target` is a URL or a `file:` / `git+` reference; anything
    else (`latest`, `2.7.0`, `^2.7`) asks for a version by name."""
    target = target.strip().strip("\"'")
    return "://" in target or target.lower().startswith(("file:", "git+"))


def _clean_token(token):
    """One word of a command without the quoting, Markdown and punctuation around it: quotes and
    backticks, `**`, link text (`[name](url)`), JSON or source escapes (`\\"`, a trailing `\\n`) and
    the `)`, `,`, `.`, `;` or `}` after it, stripped in any order."""
    token = token.split("](", 1)[0]
    previous = None
    while token != previous:
        previous = token
        token = token.strip("\"'`*\\").lstrip("[(").rstrip(".,:;)]}")
        for escape in ("\\n", "\\r", "\\t"):
            if token.endswith(escape):
                token = token[: -len(escape)]
    return token


def _bare_name(token):
    """Whether one word is a bare requirement on vamscli or vams-mcp (a `name@version` included)."""
    token = _clean_token(token)
    if "@" in token:
        name, target = token.split("@", 1)
        if _is_direct_reference(target):
            return False
        token = name
    return bool(BARE_REQUIREMENT.match(token))


def _with_direct_references(words):
    """`words` with `name @ <url>` and `name @<url>` joined into one word."""
    joined = []
    i = 0
    while i < len(words):
        if i + 2 < len(words) and words[i + 1] == "@":
            joined.append(f"{words[i]}@{words[i + 2]}")
            i += 3
        elif i + 1 < len(words) and words[i + 1].startswith("@") and len(words[i + 1]) > 1:
            joined.append(words[i] + words[i + 1])
            i += 2
        else:
            joined.append(words[i])
            i += 1
    return joined


def _requirements(verb, words):
    """What one install command asks its installer to resolve: the requirement words, and the names
    of the dependency groups a `pip install --group` reads."""
    head = verb.lower().split()
    tool = re.split(r"[\\/]", head[0])[-1]
    sub = head[-1]
    uv = tool.startswith("uv")
    pip = (tool.startswith("pip") and not tool.startswith(("pipx", "pipenv"))) or (
        uv and "pip" in head
    )
    words = _with_direct_references([w for w in (_clean_token(w) for w in words) if w])
    if pip and "--no-index" in words:
        return [], set()
    takes_requirement = REQUIREMENT_OPTIONS | ({"-w"} if uv else set())
    named, positional, groups, from_given = [], [], set(), False
    i = 0
    while i < len(words):
        word = words[i]
        if not word.startswith("-") or word == "-":
            positional.append(word)
            i += 1
            continue
        option, has_value, value = word.partition("=")
        if not has_value and (option in takes_requirement or option in VALUE_OPTIONS):
            value = words[i + 1] if i + 1 < len(words) else ""
            i += 1
        if option in takes_requirement:
            named.extend(value.split(","))
            from_given = from_given or option in ("--from", "--spec")
        elif option == "--group" and pip:
            groups.add(value.rsplit(":", 1)[-1].lower())
        i += 1
    if tool.startswith(("conda", "mamba", "micromamba")):
        # `channel::name` and `name=version`.
        positional = [re.sub(r"(?<![=<>!~])=(?!=)", "==", w.split("::")[-1]) for w in positional]
    if tool.startswith("uvx") or (sub == "run" and (tool.startswith("pipx") or "tool" in head)):
        return named + ([] if from_given else positional[:1]), groups
    if uv and sub == "run":
        return named, groups
    if tool.startswith("pipx") and sub == "inject":
        return named + positional[1:], groups
    return named + (positional[1:] if from_given else positional), groups


def _joined(text):
    """`text` with shell (`\\`, comment-only lines after it included) and PowerShell (`` ` ``) line
    continuations joined into one line."""
    text = re.sub(r"\\\r?\n(?:[ \t]*#[^\n]*\r?\n)*", " ", text)
    return re.sub(r"(?<=[ \t])`\r?\n", " ", text)


def by_name_installs(text, groups=None):
    """The install commands in `text` that name vamscli or vams-mcp as a bare requirement, or read a
    dependency group that does (`groups`: the group names; by default, the repository's)."""
    hits = []
    for match in INSTALL_COMMAND.finditer(_joined(text)):
        verb = match.group(0)[: match.start(1) - match.start(0)]
        requirements, read_groups = _requirements(verb, match.group(1).split())
        if read_groups and groups is None:
            groups = _groups_naming_the_packages()
        if any(_bare_name(r) for r in requirements) or read_groups & set(groups or ()):
            hits.append(match.group(0).strip())
    return hits


def _string_end(text, i, end):
    """The index after the string literal that opens at `text[i]`, or None when it does not close on
    its line."""
    quote = text[i]
    j = i + 1
    while j < end and text[j] not in (quote, "\n"):
        j += 2 if text[j] == "\\" else 1
    return j + 1 if j < end and text[j] == quote else None


def _object_end(text, i, end):
    """The index after the `{...}` that opens at `text[i]`, or None when it does not close."""
    depth = 0
    while i < end:
        if text[i] in "\"'":
            after = _string_end(text, i, end)
            if after is None:
                return None
            i = after
            continue
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        i += 1
        if depth == 0:
            return i
    return None


def _sequence(text, start, depth=0):
    """The words of the list or tuple that opens at `text[start]`, and the index after it; None when
    it does not close within MAX_SPAN characters. A string is its text, an inner list or tuple is read
    in place, and any other item (a name, a call, an object) is the placeholder `_`."""
    if depth > 20:
        return None
    close = {"[": "]", "(": ")"}[text[start]]
    end = min(len(text), start + MAX_SPAN)
    items, pieces, i = [], [], start + 1
    while i < end:
        ch = text[i]
        if ch in "\"'":
            after = _string_end(text, i, end)
            if after is None:
                return None
            pieces.append(text[i + 1 : after - 1])
            i = after
        elif ch in "[(":
            inner = _sequence(text, i, depth + 1)
            if inner is None:
                return None
            pieces.append(inner[0])
            i = inner[1]
        elif ch == "{":
            i = _object_end(text, i, end)
            if i is None:
                return None
            pieces.append(None)
        elif ch == "," or ch == close:
            items.append(pieces)
            pieces = []
            i += 1
            if ch == close:
                words = []
                for item in items:
                    if len(item) == 1 and isinstance(item[0], (str, list)):
                        words.extend([item[0]] if isinstance(item[0], str) else item[0])
                    elif item:
                        words.append("_")
                return words, i
        elif ch in ")]}":
            return None
        else:
            if not ch.isspace():
                pieces.append(None)
            i += 1
    return None


def list_form_installs(text):
    """Lists or tuples of strings that run an installer on vamscli or vams-mcp by name."""
    spans = []
    for opening in re.finditer(r"[\[(]", text):
        parsed = _sequence(text, opening.start())
        if parsed is None:
            continue
        words, after = parsed
        # The items read as one command line, the way the program runs them.
        if len(words) > 1 and by_name_installs(" ".join(w.replace("\n", " ") for w in words)):
            spans.append((opening.start(), after))
    # A list inside a call makes the call a hit as well: report the innermost span.
    innermost = [
        (a, b)
        for a, b in spans
        if not any((c, d) != (a, b) and a <= c and d <= b for c, d in spans)
    ]
    return [" ".join(text[a:b].split())[:200] for a, b in innermost]


def _yaml_value(value):
    """A YAML scalar without a trailing comment or quotes."""
    return re.sub(r"\s+#.*$", "", value or "").strip().strip("\"'")


def _yaml_mapping(lines, number, column, opens_here):
    """The line numbers of the YAML mapping holding the key at `column` on line `number`."""

    def layout(line):
        found = YAML_LINE.match(line)
        return len(found.group(1)), found.group(2) or ""

    def skip(line):
        return not line.strip() or line.lstrip().startswith("#")

    first = number
    if not opens_here:
        j = number - 1
        while j >= 0:
            if not skip(lines[j]):
                indent, dash = layout(lines[j])
                if indent < column:
                    if dash and indent + len(dash) == column:
                        first = j  # `- key:` opens the mapping
                    break
                first = j
            j -= 1
    last = number
    j = number + 1
    while j < len(lines):
        if not skip(lines[j]):
            if layout(lines[j])[0] < column:
                break
            last = j
        j += 1
    return range(first, last + 1)


def _yaml_args(lines, mapping, column):
    """The `args` of the YAML mapping on the lines `mapping`, its key at `column`."""
    for number in mapping:
        found = YAML_LINE.match(lines[number])
        if found.group(3) != "args" or len(found.group(1)) + len(found.group(2) or "") != column:
            continue
        inline = _yaml_value(found.group(4))
        if inline.startswith("["):
            return [_yaml_value(item) for item in inline.strip("[]").split(",") if item.strip()]
        args = []
        for line in lines[number + 1 : mapping.stop]:
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            item = YAML_LINE.match(line)
            if not item.group(2) or len(item.group(1)) < column:
                break
            args.append(_yaml_value(line.split("-", 1)[1]))
        return args
    return []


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
        found = YAML_LINE.match(line)
        if found.group(3) not in ("command", "cmd"):
            continue
        command = _yaml_value(found.group(4))
        if not command or command.startswith(("[", "{")):
            continue
        column = len(found.group(1)) + len(found.group(2) or "")
        mapping = _yaml_mapping(lines, number, column, opens_here=bool(found.group(2)))
        args = _yaml_args(lines, mapping, column)
        joined = " ".join([command] + args)
        if args and by_name_installs(joined):
            hits.append(joined[:200])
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
    """Items of a conda environment file (a top-level `dependencies:` list, block or inline), its
    `pip:` list included, that name vamscli or vams-mcp: conda resolves a bare name from a channel,
    pip from an index."""
    if not re.search(r"^dependencies\s*:", text, re.MULTILINE):
        return []
    items = [
        (line.strip(), m.group(1))
        for line in text.splitlines()
        if (m := re.match(r"^\s*-\s*(\S.*?)\s*$", line))
    ]
    for inline in re.findall(r"^dependencies\s*:\s*\[([^\]]*)\]", text, re.MULTILINE):
        items.extend((item.strip(), item.strip()) for item in inline.split(",") if item.strip())
    return [
        shown
        for shown, item in items
        if _is_package_name(_requirement_name(item.strip("\"'").split("::")[-1]))
    ]


def inline_script_hits(text):
    """Dependencies of a PEP 723 inline script metadata block that name vamscli or vams-mcp:
    `uv run` and `pipx run` resolve them by name."""
    hits = []
    for block in SCRIPT_BLOCK.finditer(text):
        body = "\n".join(
            line[2:] if line.startswith("# ") else line[1:] for line in block.group(1).splitlines()
        )
        try:
            dependencies = tomllib.loads(body).get("dependencies", [])
        except tomllib.TOMLDecodeError:
            continue
        hits += [
            d for d in dependencies if isinstance(d, str) and _is_package_name(_requirement_name(d))
        ]
    return hits


def _local_sources(data):
    """The names `[tool.uv.sources]` maps to a local path or the uv workspace."""
    return {
        name.lower()
        for name, source in data.get("tool", {}).get("uv", {}).get("sources", {}).items()
        if isinstance(source, dict)
        and (
            ("path" in source and "://" not in str(source["path"]))
            or source.get("workspace") is True
        )
    }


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

    local_sources = _local_sources(data)
    uv_groups = list(data.get("dependency-groups", {}).values())
    uv_groups.append(data.get("tool", {}).get("uv", {}).get("dev-dependencies", []))
    for group in uv_groups:
        for req in group:
            name = _requirement_name(req) if isinstance(req, str) else None
            if _is_package_name(name) and name.lower() not in local_sources:
                hits.append(req)
    return hits


def _strings(node):
    """The string constants under an AST node, skipping dictionary keys."""
    if isinstance(node, ast.Dict):
        for value in node.values:
            yield from _strings(value)
    elif isinstance(node, ast.Constant) and isinstance(node.value, str):
        yield node.value
    else:
        for child in ast.iter_child_nodes(node):
            yield from _strings(child)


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
            for value in _strings(keyword.value):
                for requirement in value.splitlines():
                    if _is_package_name(_requirement_name(requirement)):
                        hits.append(requirement.strip())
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
    return data.decode("utf-8-sig", errors="replace")


@functools.lru_cache(maxsize=None)
def _groups_naming_the_packages():
    """Names of the `[dependency-groups]` in the repository's pyproject.toml files that list vamscli
    or vams-mcp: `pip install --group <name>` reads such a group and resolves its entries by name.
    """
    groups = set()
    for rel in _tracked_files(REPO_ROOT):
        if Path(rel).name != "pyproject.toml":
            continue
        text = _read_text(REPO_ROOT, rel)
        if not text or not re.search(NAME, text, re.IGNORECASE):
            continue
        for name, entries in tomllib.loads(text).get("dependency-groups", {}).items():
            if any(isinstance(e, str) and _is_package_name(_requirement_name(e)) for e in entries):
                groups.add(name.lower())
    return frozenset(groups)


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
        if not (re.search(NAME, text, re.IGNORECASE) or "--group" in text):
            continue  # every finding names one of the packages or reads a group that does
        found = by_name_installs(text) + list_form_installs(text) + host_config_installs(text)
        base = Path(rel).name
        if base.lower().endswith((".yml", ".yaml")):
            found += conda_env_hits(text)
        if base.endswith(".py"):
            found += inline_script_hits(text)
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
        # A quoted command followed by punctuation.
        'os.system("pip install vamscli")\n',
        'subprocess.run("pip install vamscli", shell=True, check=True)\n',
        'Run "pip install vamscli".\n',
        "Run 'pip install vams-mcp', then restart.\n",
        'execSync("pip install vamscli");\n',
        '{"postCreateCommand": "pip install vamscli", "forwardPorts": [3000]}\n',
        '{"postCreateCommand": "pip install \\"vamscli>=2.7\\""}',
        'userData.addCommands("pip install vamscli\\n");',
        '"%pip install vamscli\\n",',
        # The name alone as link text, PEP 508 parentheses, extras with a space.
        "Install it with pip install [vamscli](https://example.com/vamscli/).",
        'pip install "vamscli(>=2.7)"',
        'pip install "vams-mcp[remote, dev]"',
        # More pip and uv spellings.
        "python -mpip install vamscli",
        "pip2 install vamscli",
        "uv tool upgrade vamscli",
        "uv tool --quiet install vamscli",
        "uv --directory tools/VamsMCP add vamscli",
        "uv --directory /path/to/VamsMCP run --with vamscli vams-mcp",
        "uv run -w vamscli vamscli --version",
        "C:\\Users\\you\\.local\\bin\\uv.exe tool run vams-mcp",
        # conda's version and channel forms.
        "conda install -c conda-forge vamscli=2.7.0",
        "mamba install conda-forge::vams-mcp",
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
        # What runs after `--from` / `--spec` is a command name, not a requirement.
        "uvx --from ./tools/VamsMCP/dist/vams_mcp-2.7.0-py3-none-any.whl vams-mcp",
        "uvx --from ./tools/VamsMCP vams-mcp",
        "pipx run --spec ./tools/VamsMCP vams-mcp",
        # The arguments of the command a runner starts are not requirements.
        "uvx --with ./tools/VamsCLI ./tools/VamsMCP --help vamscli",
        # pipx inject's first argument is the app it adds to.
        "pipx inject vamscli ./tools/VamsMCP",
        # pip reads only --find-links with --no-index.
        "pip install --no-index --find-links ./dist vamscli",
        # An option's value is not a requirement.
        "cd tools && pip install -e VamsCLI",
        "pip install --target vamscli-site ./tools/VamsCLI",
        "conda create --name=vamscli python=3.12",
        "uv add --group cli ../VamsCLI",
    ],
)
def test_installs_from_files_and_paths_pass(text):
    assert not by_name_installs(text), text


def test_pip_install_group_reads_a_group_that_names_a_package():
    # pip reads [dependency-groups] but not [tool.uv.sources], so a group that lists vamscli is
    # resolved by name.
    assert by_name_installs("pip install --group cli", groups={"cli"})
    assert by_name_installs("pip install --group tools/VamsMCP/pyproject.toml:cli", groups={"cli"})
    assert by_name_installs("uv pip install --group=cli", groups={"cli"})
    assert not by_name_installs("pip install --group dev", groups={"cli"})
    assert not by_name_installs("uv sync --group cli", groups={"cli"})
    # Control: the repository's own groups are read, and tools/VamsMCP's `cli` group is one of them.
    assert "cli" in _groups_naming_the_packages()
    assert by_name_installs("pip install --group cli")


@pytest.mark.parametrize(
    "text",
    [
        'subprocess.run([sys.executable, "-m", "pip", "install", "vamscli"], check=True)',
        'RUN ["pip", "install", "--no-cache-dir", "vamscli"]',
        "args = ['/opt/venv/bin/pip3', 'install', '-U', 'vams-mcp==2.7.0']",
        'cmd = [\n    "uv",\n    "pip",\n    "install",\n    "vams_mcp",\n]',
        'subprocess.check_call(("pip", "install", "vamscli"))',
        'subprocess.run(("uvx", "vams-mcp@latest"))',
        # Extras, a call or a subscript among the items, and an inner list.
        'cmd = ["pip", "install", "vams-mcp[remote]"]',
        'RUN ["pip", "install", "--no-cache-dir", "vams-mcp[remote]"]',
        'subprocess.check_call((sys.executable, "-m", "pip", "install", "vamscli", "--target", str(t)))',
        'subprocess.run([sys.executable, "-m", "pip", "install", "--target", str(dirs[0]), "vamscli"])',
        'execFileSync("uvx", ["vams-mcp"], { env: buildEnv() });',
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
        'subprocess.run(["pip", "install", "--target", str(dirs[0]), "./dist/vamscli-2.7.0-py3-none-any.whl"])',
    ],
)
def test_list_form_installs_from_files_and_paths_pass(text):
    assert not list_form_installs(text), text


def test_a_list_inside_a_call_is_reported_once():
    assert list_form_installs('subprocess.run(["pip", "install", "vamscli"], check=True)\n') == [
        '["pip", "install", "vamscli"]'
    ]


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
    # An inline list and a channel prefix.
    assert conda_env_hits("dependencies: [python=3.12, pip, vamscli]\n") == ["vamscli"]
    assert conda_env_hits("dependencies:\n  - conda-forge::vams-mcp\n") == [
        "- conda-forge::vams-mcp"
    ]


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
        # A list between command and args (the documentation's own sample has autoApprove), extras
        # in args, and args first with a list between.
        '{"mcpServers": {"vams": {"command": "uvx", "disabled": false, "autoApprove": [], "args": ["vams-mcp"]}}}',
        '{\n "command": "uvx",\n "env": {},\n'
        ' "autoApprove": ["vams_status", "list_databases"],\n "args": ["vams-mcp"]\n}',
        '{"command": "uvx", "args": ["vams-mcp[remote]"], "env": {}}',
        '[mcp_servers.vams]\ncommand = "uvx"\nargs = ["vams-mcp[remote]"]\n',
        '{"args": ["vams-mcp@latest"], "autoApprove": ["vams_status"], "command": "uvx"}',
        # Windows paths, uv with options, and Goose's `cmd`.
        '{"command": "C:\\\\Users\\\\you\\\\.local\\\\bin\\\\uv.exe", "args": ["tool", "run", "vams-mcp"]}',
        '{"command": "uv", "args": ["--directory", "/path/to/VamsMCP", "run", "--with", "vamscli", "vams-mcp"]}',
        "extensions:\n  vams:\n    cmd: uvx\n    args: [vams-mcp]\n",
        # YAML items at the same indent as args:, a comment after an item, and args: first.
        "servers:\n  vams:\n    command: uvx\n    args:\n    - vams-mcp\n",
        "servers:\n  vams:\n    command: uvx\n    args:\n      - vams-mcp  # the VAMS server\n",
        "servers:\n  vams:\n    args:\n      - vams-mcp\n    command: uvx\n",
        "servers:\n  - args:\n      - vams-mcp\n    command: uvx\n",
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
        '{"command": "uvx", "args": ["--from", "/path/to/tools/VamsMCP", "vams-mcp"]}',
        # Another server's args are not this one's.
        "servers:\n  a:\n    command: uvx\n    args: [other-server]\n"
        "  b:\n    command: vams-mcp\n    args:\n      - vams-mcp\n",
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


def test_inline_script_metadata_and_more_package_file_forms_are_checked():
    script = '# /// script\n# requires-python = ">=3.12"\n# dependencies = [\n#   "vamscli>=2.7",\n# ]\n# ///\n'
    assert inline_script_hits(script + "import vamscli\n") == ["vamscli>=2.7"]
    assert inline_script_hits(script.replace('"vamscli>=2.7"', '"requests"')) == []
    # Each line of a multi-line requirement string; the keys of extras_require are extra names.
    assert setup_hits('setup(install_requires="""\nclick>=8\nvamscli>=2.7\n""")') == [
        "vamscli>=2.7"
    ]
    assert setup_hits('setup(extras_require={"vamscli": ["requests"]})') == []
    # A uv workspace member is local.
    assert (
        pyproject_hits(
            '[dependency-groups]\ncli = ["vamscli"]\n[tool.uv.sources]\nvamscli = { workspace = true }\n'
        )
        == []
    )


def test_a_byte_order_mark_does_not_hide_the_first_line(tmp_path):
    (tmp_path / "requirements.txt").write_bytes("\ufeffvamscli==2.7.0\n".encode("utf-8"))
    _, findings = _scan(root=tmp_path, files=["requirements.txt"])
    assert findings == ["requirements.txt: vamscli==2.7.0"]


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
    "tools/x/script.py": (
        '# /// script\n# dependencies = ["vams-mcp"]\n# ///\nimport vams_mcp\n',
        "vams-mcp",
    ),
    "docs/groups.md": ("pip install --group cli\n", "pip install --group cli"),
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
