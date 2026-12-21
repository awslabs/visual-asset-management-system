#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The Ubuntu GPU images upgrade glibc to a pinned version, read from one dated Ubuntu snapshot only.

The Isaac Lab training image and the GR00T image build on digest-pinned NVIDIA bases (Ubuntu 24.04 and 22.04).
Their glibc security update is one ``RUN`` that writes a sources file holding a single
``snapshot.ubuntu.com/ubuntu/<YYYYMMDDTHHMMSSZ> <codename>-security main`` entry and points both ``apt-get``
commands at it alone (``-o Dir::Etc::SourceList=<file> -o Dir::Etc::SourceParts=-``), so the step contacts no
other apt host. It selects every installed package whose source package is glibc, whatever its want flag (a
held one included, which then stops the build, because apt changes no held package under ``-y``), installs each
with ``--only-upgrade`` at the exact fixed version, removes the package lists, fails the build if the installed
package names changed, and then fails it with ``dpkg --compare-versions <installed> ge <fixed>`` if one is still
below the fix. A dated snapshot is a fixed package set, so two builds of one commit install the same packages;
the live archive lists only its newest version, so an exact pin against it would fail once Ubuntu publishes a
later one. This mirrors the named Amazon Linux release of the Lambda images
(``test_lambda_image_named_release_upgrades.py``). Move a version by changing the snapshot timestamp to one that
lists it and the version in the table below, together.

The step is held to its exact text where a small edit would weaken it: the sources entry, the selection, the
empty-selection guard, the package-name check and the floor's failing branch. No apt option or source option
that trusts an unsigned or insecure source, or allows a downgrade, and no ``|| true``, may appear in it.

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

SELECTION = (
    "pkgs=\"$(dpkg-query -W -f='${db:Status-Abbrev} ${Package} ${source:Package}\\n' "
    "| awk 'substr($1, 2, 1) == \"i\" && $3 == \"glibc\" {print $2}')\" && "
)
EMPTY_SELECTION_FAILS = 'test -n "$pkgs" && '
NAMES_BEFORE = "before=\"$(dpkg-query -W -f='${binary:Package}\\n')\" && "
NAMES_UNCHANGED = (
    "{ test \"$(dpkg-query -W -f='${binary:Package}\\n')\" = \"$before\" "
    '|| { echo "the glibc update changed the installed package names"; exit 1; }; } && '
)

# Edits that would let the step read an unsigned or insecure source, downgrade a package, or ignore a failure.
WEAKENING = {
    "trusted=": re.compile(r"trusted\s*=", re.IGNORECASE),
    "allow-insecure": re.compile(r"allow-?insecure", re.IGNORECASE),
    "allow-unauthenticated": re.compile(r"allow-?unauthenticated", re.IGNORECASE),
    "allow-downgrades": re.compile(r"allow-?downgrade", re.IGNORECASE),
    "|| true": re.compile(r"\|\|\s*(?:true|:)(?![\w-])"),
}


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


def _sources_entry(codename):
    """The step's first command, exactly: one signed entry for the dated -security pocket, written to the file."""
    return re.compile(
        re.escape(
            "RUN printf 'deb [signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] %s "
            f"{codename}-security main\\n' \""
        )
        + SNAPSHOT_URL.pattern
        + re.escape(f'" > {SOURCES_FILE} && ')
    )


@pytest.mark.parametrize("relative", sorted(PINNED_GLIBC))
def test_the_step_reads_one_dated_security_pocket_and_nothing_else(relative):
    codename, _ = PINNED_GLIBC[relative]
    step = _snapshot_step(relative)
    urls = SNAPSHOT_URL.findall(step)
    assert len(urls) == 1, f"{relative}: the snapshot URL must carry one dated timestamp (YYYYMMDDTHHMMSSZ)"
    assert _sources_entry(codename).match(step), (
        f"{relative}: the step must open with exactly one signed {codename}-security main entry written to "
        f"{SOURCES_FILE}"
    )
    assert step.count("printf") == 1 and step.count(SOURCES_FILE) == 4, (
        f"{relative}: the sources file is written once, by the one printf, then only read by the two apt-get "
        "calls and removed"
    )
    apt_calls = re.findall(r"apt-get\s+(.*?)(?:&&|$)", step)
    assert len(apt_calls) == 2, f"{relative}: expected apt-get update and apt-get install, found {apt_calls}"
    for call in apt_calls:
        assert call.startswith(ONLY_THE_SNAPSHOT), f"{relative}: apt-get must read only {SOURCES_FILE}: {call}"


@pytest.mark.parametrize("relative", sorted(PINNED_GLIBC))
def test_the_step_has_no_weakening_option(relative):
    step = _snapshot_step(relative)
    found = [name for name, pattern in WEAKENING.items() if pattern.search(step)]
    assert not found, f"{relative}: the snapshot step must not contain {found}"


@pytest.mark.parametrize("relative", sorted(PINNED_GLIBC))
def test_every_installed_glibc_package_is_upgraded_to_the_exact_version_and_checked(relative):
    _, version = PINNED_GLIBC[relative]
    step = _snapshot_step(relative)
    assert SELECTION in step, (
        f"{relative}: the selection must be every installed package of source glibc, whatever its want flag"
    )
    assert '$1 == "ii"' not in step, f"{relative}: a held (hi) glibc package must not drop out of the selection"
    assert EMPTY_SELECTION_FAILS in step, f"{relative}: an empty selection must fail the build"
    assert NAMES_BEFORE in step and NAMES_UNCHANGED in step, (
        f"{relative}: the step must fail when the installed package names change"
    )
    assert "install -y --no-install-recommends --only-upgrade" in step
    assert f'$(for p in $pkgs; do echo "$p={version}"; done)' in step, (
        f"{relative}: each package must be installed at exactly {version}"
    )
    floor = f'dpkg --compare-versions "$v" ge {version} || {{ echo "$p is $v, below {version}"; exit 1; }}'
    assert floor in step, f"{relative}: the floor check must name {version} and fail the build"
    order = [
        step.index(SELECTION),
        step.index(EMPTY_SELECTION_FAILS),
        step.index(NAMES_BEFORE),
        step.index("install -y"),
        step.index("rm -rf /var/lib/apt/lists/*"),
        step.index(NAMES_UNCHANGED),
        step.index(floor),
    ]
    assert order == sorted(order), f"{relative}: select, guard, record names, install, clean, compare, check"


@pytest.mark.parametrize("relative", sorted(PINNED_GLIBC))
def test_no_other_step_adds_an_apt_source(relative):
    others = [r for r in _runs(relative) if not SNAPSHOT_HOST.search(r)]
    for run in others:
        assert "sources.list" not in run and "Dir::Etc::Source" not in run, f"{relative}: {run[:120]}"
