#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Build-source properties of the catalog Lambda image that a green `docker build` cannot show: the base image is
digest-pinned, the image installs the hashed uv.lock export in hash-checking mode from wheels, it drops root after
the last COPY, and the entrypoint chooses between the Lambda runtime and the Fargate extractor.

Durable guards (root CLAUDE.md Rule 13)."""

import os
import re
import tomllib

import pytest

from sysdata_catalog_harness import LAMBDA_DIR

pytestmark = pytest.mark.unit

_DOCKERFILE = os.path.join(LAMBDA_DIR, "Dockerfile")
_DOCKERIGNORE = os.path.join(LAMBDA_DIR, ".dockerignore")
_PYPROJECT = os.path.join(LAMBDA_DIR, "pyproject.toml")
_LOCK = os.path.join(LAMBDA_DIR, "requirements.txt")
_ENTRYPOINT = os.path.join(LAMBDA_DIR, "catalogEntrypoint.sh")
_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([A-Za-z0-9][A-Za-z0-9._!+-]*)$")
_PINNED_BASE = re.compile(
    r"^FROM\s+--platform=linux/amd64\s+public\.ecr\.aws/lambda/python:3\.12@sha256:[0-9a-f]{64}\s*$")


def _normalise(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def _instruction_lines():
    """Non-comment, non-empty lines with `\\` continuation lines joined onto their instruction."""
    with open(_DOCKERFILE, encoding="utf-8") as handle:
        raw = [line.rstrip("\n") for line in handle]
    joined, current = [], []
    for line in raw:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        continued = stripped.endswith("\\")
        current.append(stripped[:-1].strip() if continued else stripped)
        if continued:
            continue
        joined.append(" ".join(current))
        current = []
    if current:
        joined.append(" ".join(current))
    return joined


def _dependencies():
    with open(_PYPROJECT, "rb") as handle:
        project = tomllib.load(handle)
    pins = {}
    for raw in project["project"]["dependencies"]:
        match = _PIN.match(raw.strip())
        assert match, f"not an exact pin: {raw.strip()!r}"
        pins[_normalise(match.group(1))] = match.group(2)
    return pins


def _locked():
    with open(_LOCK, encoding="utf-8") as handle:
        text = handle.read()
    entries = re.findall(
        r"^([A-Za-z0-9_.-]+)==(\S+)(?: ; [^\\\n]*)? \\\n((?:\s+--hash=sha256:[0-9a-f]{64}(?: \\)?\n)+)", text,
        re.MULTILINE)
    return {_normalise(name): (version, block.count("--hash=")) for name, version, block in entries}


def test_the_base_image_is_pinned_by_digest():
    assert _PINNED_BASE.match(_instruction_lines()[0])


def test_the_logger_dependency_is_declared():
    """The vendored customLogging/logger.py imports aws_lambda_powertools, and an image function takes no layer."""
    with open(_PYPROJECT, "rb") as handle:
        dependencies = tomllib.load(handle)["project"]["dependencies"]
    assert any(entry.startswith("aws-lambda-powertools==") for entry in dependencies)


class TestDependencyLock:
    def test_the_image_installs_only_the_lock_in_hash_checking_mode_from_wheels(self):
        lines = _instruction_lines()
        installs = [line for line in lines if re.search(r"\bpip3?\s+install\b", line)]
        assert len(installs) == 1, installs
        assert "--require-hashes" in installs[0] and "--only-binary=:all:" in installs[0]
        assert re.search(r"-r \$\{LAMBDA_TASK_ROOT\}/requirements\.txt( &&|$)", installs[0]), installs[0]
        install_at = lines.index(installs[0])
        copy_lock_at = lines.index(next(line for line in lines if line.startswith("COPY requirements.txt")))
        copy_all_at = lines.index("COPY . ${LAMBDA_TASK_ROOT}/")
        assert copy_lock_at < install_at < copy_all_at

    def test_the_lock_header_names_the_command_that_regenerates_it(self):
        with open(_LOCK, encoding="utf-8") as handle:
            header = handle.read().split("\n")[:3]
        assert any("uv export --frozen" in line and "--no-hashes" not in line for line in header), header
        assert not any("--no-hashes" in line for line in header)

    def test_every_lock_entry_is_pinned_and_hashed(self):
        locked = _locked()
        assert len(locked) > len(_dependencies())  # control: the closure was locked
        with open(_LOCK, encoding="utf-8") as handle:
            entry_lines = [line for line in handle if re.match(r"^[A-Za-z0-9]", line)]
        assert len(entry_lines) == len(locked), "a lock entry is not pinned with hashes"
        assert all(hashes >= 1 for _, hashes in locked.values())

    def test_the_lock_pins_every_direct_dependency_at_its_requirements_version(self):
        locked = _locked()
        for name, version in _dependencies().items():
            assert name in locked, name
            assert locked[name][0] == version, f"{name}: lock {locked[name][0]} vs pyproject {version}"


def test_the_project_is_a_uv_project():
    with open(_PYPROJECT, encoding="utf-8") as handle:
        text = handle.read()
    assert "package = false" in text and 'exclude-newer = "7 days"' in text
    assert re.search(r'required-version = "==', text)
    assert os.path.isfile(os.path.join(LAMBDA_DIR, "uv.lock"))
    assert [n for n in os.listdir(LAMBDA_DIR) if n.startswith("requirements")] == ["requirements.txt"]


def test_drops_root_after_the_last_copy_and_before_the_entrypoint():
    lines = _instruction_lines()
    user_at = [i for i, line in enumerate(lines) if line.upper().startswith("USER ")]
    assert len(user_at) == 1
    user = lines[user_at[0]].split()[1]
    assert user not in ("root", "0") and not user.startswith("root:")
    last_copy = max(i for i, line in enumerate(lines) if line.upper().startswith("COPY "))
    entrypoint_at = [i for i, line in enumerate(lines) if line.upper().startswith("ENTRYPOINT ")]
    assert len(entrypoint_at) == 1
    assert last_copy < user_at[0] < entrypoint_at[0]
    assert user in "\n".join(line for line in lines if re.search(r"\buseradd\b", line))
    assert any(line.startswith("ENV HOME=") for line in lines)


def test_task_root_is_world_readable():
    lines = _instruction_lines()
    last_copy = max(i for i, line in enumerate(lines) if line.upper().startswith("COPY "))
    chmod_at = [i for i, line in enumerate(lines) if "chmod -R a+rX ${LAMBDA_TASK_ROOT}" in line]
    assert chmod_at and chmod_at[0] > last_copy
    assert "chmod a+rx ${LAMBDA_TASK_ROOT}/catalogEntrypoint.sh" in lines[chmod_at[0]]


def test_shadow_utils_come_before_the_install():
    lines = _instruction_lines()
    dnf_at = next(i for i, line in enumerate(lines) if "dnf install -y shadow-utils" in line)
    pip_at = next(i for i, line in enumerate(lines) if re.search(r"\bpip3?\s+install\b", line))
    assert dnf_at < pip_at


def test_the_entrypoint_chooses_between_the_runtime_and_the_extractor():
    assert 'ENTRYPOINT ["/var/task/catalogEntrypoint.sh"]' in _instruction_lines()
    with open(_ENTRYPOINT, "rb") as handle:
        data = handle.read()
    assert data.startswith(b"#!/bin/sh") and b"\r" not in data
    text = data.decode("utf-8")
    assert '"${CATALOG_RUN_MODE:-}" = "batch"' in text and "python -m fargateExtract" in text
    assert 'exec /lambda-entrypoint.sh "$@"' in text
    assert os.access(_ENTRYPOINT, os.X_OK)


def test_dockerignore_keeps_the_tests_and_the_lock_out():
    with open(_DOCKERIGNORE, encoding="utf-8") as handle:
        entries = {line.strip() for line in handle if line.strip() and not line.startswith("#")}
    assert {"tests", "__pycache__", "Dockerfile", ".dockerignore", "pyproject.toml", "uv.lock"} <= entries
    assert "requirements.txt" not in entries
