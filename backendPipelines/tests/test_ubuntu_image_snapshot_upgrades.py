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

The step is held to its exact command text, in order, with nothing between the commands: the sources entry
written by the one ``printf``, the selection, the empty-selection guard, the package-name record, each
``apt-get`` call up to its ``&&``, the clean-up, the package-name check and the floor loop. It fails only through
the two known branches (``|| { ...; exit 1; }``). No option that trusts an unsigned or insecure source, skips a
TLS check, allows a downgrade or changes a held package, and no ``|| true`` or ``exit 0``, may appear in it. No
other instruction of the Dockerfile may change what apt reads or trusts (apt configuration, sources, keyrings).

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
    "backendPipelines/genAi/nvidia/cosmos/3/container/Dockerfile": ("noble", "2.39-0ubuntu8.13"),
    "backendPipelines/genAi/nvidia/cosmos/predict/containerv2.5/Dockerfile": ("noble", "2.39-0ubuntu8.13"),
    "backendPipelines/genAi/nvidia/cosmos/reason/container/Dockerfile": ("noble", "2.39-0ubuntu8.13"),
    "backendPipelines/genAi/nvidia/cosmos/transfer/container/Dockerfile": ("noble", "2.39-0ubuntu8.13"),
}

# The Cosmos images build on the CUDA base pinned by digest: a re-pointed tag cannot change a rebuild.
COSMOS_DOCKERFILES = sorted(r for r in PINNED_GLIBC if "/cosmos/" in r)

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
SHOW_SELECTION = 'echo "glibc packages: $pkgs" && '
NAMES_BEFORE = "before=\"$(dpkg-query -W -f='${binary:Package}\\n')\" && "
UPDATE_CALL = f"apt-get {ONLY_THE_SNAPSHOT} update && "
# The only prefix an apt-get call may carry (the GR00T image sets it with ENV instead).
INSTALL_ENV = "DEBIAN_FRONTEND=noninteractive "
CLEAN = f"rm -rf /var/lib/apt/lists/* {SOURCES_FILE} && "
NAMES_FAIL_BRANCH = '|| { echo "the glibc update changed the installed package names"; exit 1; }'
NAMES_UNCHANGED = "{ test \"$(dpkg-query -W -f='${binary:Package}\\n')\" = \"$before\" " + NAMES_FAIL_BRANCH + "; } && "
FLOOR_LOOP_HEAD = "for p in $pkgs; do v=\"$(dpkg-query -W -f='${Version}' \"$p\")\"; "

# Options that let the step read an unsigned or insecure source, skip a TLS check, downgrade or change a held
# package, or ignore a failure, in any spelling apt accepts (a flag, a source option or an apt option).
WEAKENING = {
    "trusted=": re.compile(r"trusted\s*=", re.IGNORECASE),
    "allow-insecure": re.compile(r"allow-?insecure", re.IGNORECASE),
    "allow-unauthenticated": re.compile(r"allow-?unauthenticated", re.IGNORECASE),
    "allow-downgrades": re.compile(r"allow-?downgrade", re.IGNORECASE),
    "allow-change-held-packages": re.compile(r"allow-?change-?held", re.IGNORECASE),
    "force-yes": re.compile(r"force-?yes", re.IGNORECASE),
    "Verify-Peer / Verify-Host": re.compile(r"verify-?(?:peer|host)", re.IGNORECASE),
    "|| true": re.compile(r"\|\|\s*(?:true|:)(?![\w-])"),
    "exit 0": re.compile(r"\bexit\s+0\b"),
}

# Text another instruction would need to change what apt reads or trusts in the step: apt configuration, sources
# and keyrings.
APT_SETUP = ("/etc/apt", "apt.conf", "APT_CONFIG", "sources.list", "Dir::Etc::", "apt-key", "/usr/share/keyrings")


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


def _all_instructions(relative):
    return _instructions((REPO_ROOT / relative).read_text(encoding="utf-8"))


def _runs(relative):
    return [i for i in _all_instructions(relative) if i.startswith("RUN ")]


def _snapshot_step(relative):
    steps = [r for r in _runs(relative) if SNAPSHOT_HOST.search(r)]
    assert len(steps) == 1, f"{relative}: expected one RUN that reads snapshot.ubuntu.com, found {len(steps)}"
    return steps[0]


def _sources_entry(codename):
    """The step's first command, exactly: one signed entry for the dated -security pocket, written to the file."""
    return (
        re.escape(
            "RUN printf 'deb [signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] %s "
            f"{codename}-security main\\n' \""
        )
        + SNAPSHOT_URL.pattern
        + re.escape(f'" > {SOURCES_FILE} && ')
    )


def _install_call(version):
    return (
        f"apt-get {ONLY_THE_SNAPSHOT} install -y --no-install-recommends --only-upgrade "
        f'$(for p in $pkgs; do echo "$p={version}"; done) && '
    )


def _apt_calls(version):
    """Both apt-get calls, each whole up to its &&, with the command before them and nothing in between."""
    return (
        re.escape(NAMES_BEFORE + UPDATE_CALL)
        + f"(?:{re.escape(INSTALL_ENV)})?"
        + re.escape(_install_call(version) + CLEAN)
    )


def _floor_branch(version):
    return f'dpkg --compare-versions "$v" ge {version} || {{ echo "$p is $v, below {version}"; exit 1; }}'


def _floor_loop(version):
    return FLOOR_LOOP_HEAD + _floor_branch(version) + "; done"


@pytest.mark.parametrize("relative", sorted(PINNED_GLIBC))
def test_the_step_reads_one_dated_security_pocket_and_nothing_else(relative):
    codename, version = PINNED_GLIBC[relative]
    step = _snapshot_step(relative)
    urls = SNAPSHOT_URL.findall(step)
    assert len(urls) == 1, f"{relative}: the snapshot URL must carry one dated timestamp (YYYYMMDDTHHMMSSZ)"
    assert re.match(_sources_entry(codename), step), (
        f"{relative}: the step must open with exactly one signed {codename}-security main entry written to "
        f"{SOURCES_FILE}"
    )
    assert step.count("printf") == 1 and step.count(SOURCES_FILE) == 4, (
        f"{relative}: the sources file is written once, by the one printf, then only read by the two apt-get "
        "calls and removed"
    )
    assert step.count("apt-get") == 2 and re.search(_apt_calls(version), step), (
        f"{relative}: the step runs exactly `{UPDATE_CALL}` and `{_install_call(version)}`, each whole up to its "
        f"&&, with no other option or prefix than `{INSTALL_ENV.strip()}` on the install"
    )


@pytest.mark.parametrize("relative", sorted(PINNED_GLIBC))
def test_the_step_has_no_weakening_option(relative):
    step = _snapshot_step(relative)
    found = [name for name, pattern in WEAKENING.items() if pattern.search(step)]
    assert not found, f"{relative}: the snapshot step must not contain {found}"


@pytest.mark.parametrize("relative", sorted(PINNED_GLIBC))
def test_the_step_fails_only_through_its_known_branches(relative):
    _, version = PINNED_GLIBC[relative]
    step = _snapshot_step(relative)
    assert step.count("||") == 2 and NAMES_FAIL_BRANCH in step and _floor_branch(version) in step, (
        f"{relative}: the only `||` in the step are the package-name check's and the floor's failing branches"
    )
    assert step.count("exit") == 2 and step.count("exit 1;") == 2, (
        f"{relative}: the step exits only through `exit 1` in those two branches"
    )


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
    assert f'$(for p in $pkgs; do echo "$p={version}"; done)' in step, (
        f"{relative}: each package must be installed at exactly {version}"
    )
    assert step.endswith(_floor_loop(version)), (
        f"{relative}: the step must end with the floor loop over the selected packages, exactly: "
        f"`{_floor_loop(version)}`"
    )
    order = [
        step.index(SELECTION),
        step.index(EMPTY_SELECTION_FAILS),
        step.index(NAMES_BEFORE),
        step.index("install -y"),
        step.index("rm -rf /var/lib/apt/lists/*"),
        step.index(NAMES_UNCHANGED),
        step.index(FLOOR_LOOP_HEAD),
    ]
    assert order == sorted(order), f"{relative}: select, guard, record names, install, clean, compare, check"


@pytest.mark.parametrize("relative", sorted(PINNED_GLIBC))
def test_the_step_is_exactly_these_commands_in_this_order(relative):
    codename, version = PINNED_GLIBC[relative]
    step = _snapshot_step(relative)
    whole = (
        _sources_entry(codename)
        + re.escape(SELECTION + EMPTY_SELECTION_FAILS + SHOW_SELECTION)
        + _apt_calls(version)
        + re.escape(NAMES_UNCHANGED + _floor_loop(version))
    )
    assert re.fullmatch(whole, step), (
        f"{relative}: the snapshot step must be exactly the commands this test names, in order, with nothing "
        "added between them"
    )


@pytest.mark.parametrize("relative", sorted(PINNED_GLIBC))
def test_no_other_instruction_changes_what_apt_reads_or_trusts(relative):
    step = _snapshot_step(relative)
    others = [i for i in _all_instructions(relative) if i != step]
    assert others, f"{relative}: the Dockerfile has instructions besides the snapshot step"
    # `|| true` and `exit 0` in another instruction do not reach the step; an apt option there could, through a
    # configuration file.
    apt_options = {name: pattern for name, pattern in WEAKENING.items() if name not in ("|| true", "exit 0")}
    for instruction in others:
        found = [text for text in APT_SETUP if text in instruction]
        found += [name for name, pattern in apt_options.items() if pattern.search(instruction)]
        assert not found, f"{relative}: {found} in {instruction[:120]}"


@pytest.mark.parametrize("relative", COSMOS_DOCKERFILES)
def test_the_cosmos_base_image_is_pinned_by_digest(relative):
    text = (REPO_ROOT / relative).read_text(encoding="utf-8")
    assert re.search(r"^FROM nvidia/cuda:12\.8\.1-cudnn-devel-ubuntu24\.04@sha256:[0-9a-f]{64}$", text, re.MULTILINE)
