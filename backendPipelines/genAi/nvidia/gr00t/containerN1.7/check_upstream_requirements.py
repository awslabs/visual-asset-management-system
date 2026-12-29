#!/usr/bin/env python3
# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Fail the image build when Isaac-GR00T's dependency list differs from the copy this image locks.

uv.lock is resolved from a copy of Isaac-GR00T's `dependencies` (pyproject.toml here) and of the x86_64 flash-attn
wheel its `[tool.uv.sources]` names, both recorded in upstream-requirements.json. This script compares that record
with the pyproject.toml of the clone at STABLE_COMMIT, so a moved pin, a hand-edited copy or a changed upstream file
stops the build before anything is installed.

Usage: check_upstream_requirements.py <upstream pyproject.toml> <upstream-requirements.json>

The image's system Python is 3.12, so the upstream file is read with tomllib (standard library); no package is
installed at this point of the build.
"""

import json
import sys
import tomllib

# The flash-attn source entry the image installs: upstream's x86_64 wheel.
X86_64_MARKER = "platform_machine == 'x86_64'"


def load_record(path):
    """The recorded list and wheel, or a SystemExit with one line saying what is wrong with the record."""
    try:
        with open(path, encoding="utf-8") as handle:
            recorded = json.load(handle)
    except OSError as exc:
        raise SystemExit(f"cannot read the record {path}: {exc.strerror or exc}")
    except ValueError as exc:
        raise SystemExit(f"the record {path} is not valid JSON: {exc}")
    if not isinstance(recorded, dict):
        raise SystemExit(f"the record {path} is not a JSON object")
    value = recorded.get("dependencies")
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise SystemExit(f"the record {path} has no `dependencies` list of requirement strings")
    for key in ("commit", "flashAttnWheel"):
        if not isinstance(recorded.get(key), str) or not recorded[key]:
            raise SystemExit(f"the record {path} has no `{key}`")
    return recorded


def read_upstream(path):
    """Upstream's `dependencies` list and its x86_64 flash-attn wheel URL, or a SystemExit naming what is missing."""
    try:
        with open(path, "rb") as handle:
            data = tomllib.load(handle)
    except OSError as exc:
        raise SystemExit(f"cannot read the upstream pyproject.toml {path}: {exc.strerror or exc}")
    except tomllib.TOMLDecodeError as exc:
        raise SystemExit(f"the upstream pyproject.toml {path} is not valid TOML: {exc}")
    dependencies = data.get("project", {}).get("dependencies")
    if not isinstance(dependencies, list) or not all(isinstance(item, str) for item in dependencies):
        raise SystemExit("the upstream pyproject.toml has no [project] `dependencies` list")
    sources = data.get("tool", {}).get("uv", {}).get("sources", {}).get("flash-attn")
    entries = sources if isinstance(sources, list) else [sources] if isinstance(sources, dict) else []
    wheels = [
        entry.get("url")
        for entry in entries
        if isinstance(entry, dict) and X86_64_MARKER in str(entry.get("marker", "")) and entry.get("url")
    ]
    if len(wheels) != 1:
        raise SystemExit(
            "the upstream pyproject.toml does not name exactly one x86_64 flash-attn wheel in [tool.uv.sources]"
        )
    return dependencies, wheels[0]


def compare(recorded, upstream_dependencies, upstream_wheel):
    """The differences between the record and upstream, one line each; empty when they match."""
    problems = []
    want = recorded["dependencies"]
    for entry in upstream_dependencies:
        if entry not in want:
            problems.append(f"dependencies: upstream has {entry!r}, the copy does not")
    for entry in want:
        if entry not in upstream_dependencies:
            problems.append(f"dependencies: the copy has {entry!r}, upstream does not")
    if not problems and want != upstream_dependencies:
        problems.append("dependencies: same entries in a different order")
    if recorded["flashAttnWheel"] != upstream_wheel:
        problems.append(f"flash-attn wheel: upstream names {upstream_wheel!r}, the copy {recorded['flashAttnWheel']!r}")
    return problems


def main(argv):
    if len(argv) != 3:
        raise SystemExit(__doc__)
    recorded = load_record(argv[2])
    dependencies, wheel = read_upstream(argv[1])
    problems = compare(recorded, dependencies, wheel)
    if problems:
        print("Isaac-GR00T's dependency list differs from the copy this image locks:", file=sys.stderr)
        for problem in problems:
            print(f"  {problem}", file=sys.stderr)
        print(
            "Update upstream-requirements.json and the matching lines of pyproject.toml, run `uv lock`, "
            "and re-export requirements.lock and requirements-build.lock.",
            file=sys.stderr,
        )
        return 1
    print(
        f"Isaac-GR00T {recorded['commit']}: {len(dependencies)} dependencies and the flash-attn wheel match the "
        "locked copy"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
