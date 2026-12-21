#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The Ubuntu GPU images upgrade glibc to a pinned version, read from one dated Ubuntu snapshot only.

The Isaac Lab training image and the GR00T image build on digest-pinned NVIDIA bases (Ubuntu 24.04 and 22.04).
Their glibc security update is one ``RUN`` that writes a sources file holding a single
``snapshot.ubuntu.com/ubuntu/<YYYYMMDDTHHMMSSZ> <codename>-security main`` entry and points both ``apt-get``
commands at it alone (``-o Dir::Etc::SourceList=<file> -o Dir::Etc::SourceParts=-``), so the step contacts no
other apt host. It selects the installed packages whose source package is glibc, installs each with
``--only-upgrade`` at the exact fixed version, removes the package lists, and then fails the build with
``dpkg --compare-versions <installed> ge <fixed>`` if one is still below the fix. A dated snapshot is a fixed
package set, so two builds of one commit install the same packages; the live archive lists only its newest
version, so an exact pin against it would fail once Ubuntu publishes a later one. This mirrors the named Amazon
Linux release of the Lambda images (``test_lambda_image_named_release_upgrades.py``). Move a version by changing
the snapshot timestamp to one that lists it and the version in the table below, together.

Read from each Dockerfile instruction by instruction, with continuation lines joined.
"""

import pathlib
import re

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]

# Dockerfile -> (Ubuntu codename of its base, the glibc version every installed glibc package is upgraded to)
PINNED_GLIBC = {
    "backendPipelines/simulation/isaacLabTraining/container/Dockerfile": ("noble", "2.39-0ubuntu8.13"),
    "backendPipelines/genAi/nvidia/gr00t/container/Dockerfile": ("jammy", "2.35-0ubuntu3.19"),
}

SOURCES_FILE = "/tmp/vams-glibc-snapshot.list"
ONLY_THE_SNAPSHOT = f"-o Dir::Etc::SourceList={SOURCES_FILE} -o Dir::Etc::SourceParts=-"
SNAPSHOT_URL = re.compile(r"https://snapshot\.ubuntu\.com/ubuntu/(\d{8}T\d{6}Z)")
# Any URL on the snapshot host, dated or not: selects the step, so an undated one fails the dated-URL check.
SNAPSHOT_HOST = re.compile(r"https?://snapshot\.ubuntu\.com/")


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


def _runs(relative):
    text = (REPO_ROOT / relative).read_text(encoding="utf-8")
    return [i for i in _instructions(text) if i.startswith("RUN ")]


def _snapshot_step(relative):
    steps = [r for r in _runs(relative) if SNAPSHOT_HOST.search(r)]
    assert len(steps) == 1, f"{relative}: expected one RUN that reads snapshot.ubuntu.com, found {len(steps)}"
    return steps[0]


@pytest.mark.parametrize("relative", sorted(PINNED_GLIBC))
def test_the_step_reads_one_dated_security_pocket_and_nothing_else(relative):
    codename, _ = PINNED_GLIBC[relative]
    step = _snapshot_step(relative)
    urls = SNAPSHOT_URL.findall(step)
    assert len(urls) == 1, f"{relative}: the snapshot URL must carry one dated timestamp (YYYYMMDDTHHMMSSZ)"
    assert f"%s {codename}-security main" in step, f"{relative}: the only entry must be {codename}-security main"
    assert f"> {SOURCES_FILE}" in step
    assert "signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg" in step
    apt_calls = re.findall(r"apt-get\s+(.*?)(?:&&|$)", step)
    assert len(apt_calls) == 2, f"{relative}: expected apt-get update and apt-get install, found {apt_calls}"
    for call in apt_calls:
        assert call.startswith(ONLY_THE_SNAPSHOT), f"{relative}: apt-get must read only {SOURCES_FILE}: {call}"


@pytest.mark.parametrize("relative", sorted(PINNED_GLIBC))
def test_installed_glibc_packages_are_upgraded_to_the_exact_version_and_checked(relative):
    _, version = PINNED_GLIBC[relative]
    step = _snapshot_step(relative)
    assert "dpkg-query -W -f='${db:Status-Abbrev} ${Package} ${source:Package}\\n'" in step
    assert "$3 == \"glibc\"" in step, f"{relative}: the selection must be the installed packages of source glibc"
    assert "install -y --no-install-recommends --only-upgrade" in step
    assert f'echo "$p={version}"' in step, f"{relative}: each package must be installed at exactly {version}"
    assert step.index("install -y") < step.index("rm -rf /var/lib/apt/lists/*") < step.index("dpkg --compare-versions")
    assert f'dpkg --compare-versions "$v" ge {version}' in step, f"{relative}: the floor check must name {version}"


@pytest.mark.parametrize("relative", sorted(PINNED_GLIBC))
def test_no_other_step_adds_an_apt_source(relative):
    others = [r for r in _runs(relative) if not SNAPSHOT_HOST.search(r)]
    for run in others:
        assert "sources.list" not in run and "Dir::Etc::Source" not in run, f"{relative}: {run[:120]}"
