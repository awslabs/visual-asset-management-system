#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The Amazon Linux 2023 Lambda images upgrade packages only by name, from one named Amazon Linux release.

The ``public.ecr.aws/lambda/python`` base is pinned by digest, and its ``dnf`` is locked to the Amazon Linux
release the digest was built from, so the security updates come from moving the digest. A package whose update
is only in a later release is upgraded by name with ``dnf upgrade -y --releasever=2023.<n>.<yyyymmdd>
<packages>`` (``backendPipelines/CLAUDE.md``, container images). A named release is a fixed package snapshot, so
two builds of one commit install the same RPMs, and a withdrawn release fails the build instead of taking other
packages. ``--releasever=latest`` or a blanket ``dnf upgrade`` would make the image depend on the build day.

Every Dockerfile below ``backendPipelines/`` and ``backendAddons/`` that builds on the Lambda Python base is read
instruction by instruction, with continuation lines joined; every upgrade command in it must name a dated
release and at least one package by its exact name. The Debian images are held to their own rule
(``preview/3dThumbnail/container/tests/test_thumbnail_dockerfile_security_updates.py``).
"""

import pathlib
import re
import shlex

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
SEARCH_DIRS = (REPO_ROOT / "backendPipelines", REPO_ROOT / "backendAddons")
LAMBDA_BASE = re.compile(r"^FROM\s+(?:--platform=\S+\s+)?public\.ecr\.aws/lambda/python:", re.IGNORECASE)

# The images that take named-release upgrades today; each must keep at least one, so the guard is not vacuous.
EXPECTED_UPGRADING = {
    "backendPipelines/conversion/3dBasic/lambdaContainer/Dockerfile",
    "backendPipelines/preview/3dThumbnail/container/Dockerfile.lambda",
    "backendPipelines/system/genAiMetadata/containers/blender/Dockerfile",
    "backendPipelines/system/genAiMetadata/containers/media/Dockerfile",
}

PACKAGE_MANAGERS = ("dnf", "microdnf", "yum")
UPGRADE_COMMANDS = ("upgrade", "update", "upgrade-minimal", "update-minimal", "distro-sync", "dsync")
# `update` is dnf's alias of `upgrade`; the other forms can downgrade or leave packages behind.
ALLOWED_VERBS = ("upgrade", "update")
DATED_RELEASE = re.compile(r"^2023\.\d+\.\d{8}$")
PACKAGE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")


def _instructions(text):
    joined, current = [], ""
    for raw in text.splitlines():
        line = raw.strip()
        if not current and (not line or line.startswith("#")):
            continue
        if current and line.startswith("#"):
            continue  # a comment inside a continued instruction
        current = f"{current} {line}" if current else line
        if current.endswith("\\"):
            current = current[:-1].rstrip()
            continue
        joined.append(current)
        current = ""
    if current:
        joined.append(current)
    return joined


def _shell_commands(script):
    """The simple commands of a shell line as word lists, split at &&, ||, ; and | outside quotes."""
    lexer = shlex.shlex(script, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    commands, current = [], []
    for token in lexer:
        if token in ("&&", "||", ";", "|", "&"):
            commands.append(current)
            current = []
        else:
            current.append(token)
    commands.append(current)
    return [c for c in commands if c]


def upgrade_commands(run):
    """Each package-manager upgrade command of a RUN instruction, as its list of words."""
    commands = []
    for words in _shell_commands(run[len("RUN "):]):
        if pathlib.PurePath(words[0]).name not in PACKAGE_MANAGERS:
            continue
        verbs = [w for w in words[1:] if not w.startswith("-")]
        if verbs and verbs[0] in UPGRADE_COMMANDS:
            commands.append(words)
    return commands


def problems(words):
    """Why one upgrade command is not a by-name upgrade from one dated release (empty when it is)."""
    found = []
    releases, names, verb_seen, skip_next = [], [], False, False
    for i, word in enumerate(words[1:], start=1):
        if skip_next:
            skip_next = False
            continue
        if word.startswith("--releasever="):
            releases.append(word.split("=", 1)[1])
        elif word == "--releasever":
            releases.append(words[i + 1] if i + 1 < len(words) else "")
            skip_next = True
        elif word.startswith("-"):
            continue
        elif not verb_seen:
            verb_seen = True
            if word not in ALLOWED_VERBS:
                found.append(f"{word} is not a plain upgrade (it may downgrade or skip packages)")
        else:
            names.append(word)
    if len(releases) != 1 or not DATED_RELEASE.match(releases[0]):
        found.append(f"needs exactly one --releasever=2023.<n>.<yyyymmdd>, has {releases}")
    if not names:
        found.append("names no package (a blanket upgrade)")
    found += [f"{name!r} is not an exact package name" for name in names if not PACKAGE_NAME.match(name)]
    return found


def _lambda_dockerfiles():
    files = []
    for base in SEARCH_DIRS:
        for path in base.rglob("Dockerfile*"):
            if path.is_file() and any(LAMBDA_BASE.match(i) for i in _instructions(path.read_text(encoding="utf-8"))):
                files.append(path)
    return sorted(files)


def _upgrades(path):
    runs = [i for i in _instructions(path.read_text(encoding="utf-8")) if i.startswith("RUN ")]
    return [words for run in runs for words in upgrade_commands(run)]


@pytest.mark.unit
class TestLambdaImagesUpgradeByNameFromANamedRelease:
    def test_the_search_finds_the_lambda_images(self):
        found = {str(p.relative_to(REPO_ROOT)) for p in _lambda_dockerfiles()}
        assert EXPECTED_UPGRADING <= found, sorted(EXPECTED_UPGRADING - found)

    @pytest.mark.parametrize("relative", sorted(EXPECTED_UPGRADING))
    def test_each_image_keeps_its_named_release_upgrade(self, relative):
        assert _upgrades(REPO_ROOT / relative), f"{relative} no longer has a dnf upgrade"

    def test_every_upgrade_names_a_dated_release_and_its_packages(self):
        bad = {}
        for path in _lambda_dockerfiles():
            for words in _upgrades(path):
                issues = problems(words)
                if issues:
                    bad.setdefault(str(path.relative_to(REPO_ROOT)), []).append((" ".join(words), issues))
        assert not bad, bad


@pytest.mark.unit
class TestTheCheckerItself:
    """Controls: the forms the rule refuses are refused, the form the images use passes."""

    @pytest.mark.parametrize("run", [
        "RUN dnf upgrade -y && dnf clean all",
        "RUN dnf -y update",
        "RUN dnf upgrade -y --releasever=latest rpm rpm-libs",
        "RUN dnf upgrade -y --releasever=2023.12.20261127",
        "RUN dnf upgrade -y rpm rpm-libs",
        "RUN dnf install -y shadow-utils && dnf upgrade -y --releasever=2023.12.20261127 'rpm*'",
        "RUN /usr/bin/dnf distro-sync -y --releasever=2023.12.20261127 rpm",
        "RUN yum update -y --releasever 2023.12 rpm",
    ])
    def test_a_floating_or_blanket_upgrade_is_refused(self, run):
        commands = upgrade_commands(run)
        assert commands, run
        assert any(problems(words) for words in commands), run

    def test_the_named_release_form_passes(self):
        run = ("RUN dnf install -y shadow-utils tar xz && dnf upgrade -y --releasever=2023.12.20261127 rpm rpm-libs"
               " && dnf clean all")
        commands = upgrade_commands(run)
        assert len(commands) == 1
        assert problems(commands[0]) == []

    def test_an_install_is_not_read_as_an_upgrade(self):
        assert upgrade_commands("RUN dnf install -y --setopt=install_weak_deps=0 mesa-libGL && dnf clean all") == []
