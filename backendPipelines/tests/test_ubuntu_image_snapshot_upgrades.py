#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The Ubuntu GPU images upgrade named packages to pinned versions, read from dated Ubuntu snapshots only.

The Isaac Lab training image, the GR00T image and the Cosmos images build on digest-pinned NVIDIA bases (Ubuntu
24.04; GR00T 22.04). Their security update (glibc in all, shadow in the Ubuntu 24.04 ones) is one ``RUN`` that writes
a sources file holding one ``snapshot.ubuntu.com/ubuntu/<YYYYMMDDTHHMMSSZ> <codename>-security main`` entry per
dated snapshot and points both ``apt-get`` commands at it alone
(``-o Dir::Etc::SourceList=<file> -o Dir::Etc::SourceParts=-``), so the step contacts no other apt host. For each
pinned source package it selects every installed binary package built from it, whatever its want flag (a held one
included, which then stops the build, because apt changes no held package under ``-y``), installs each with
``--only-upgrade`` at the exact fixed version, removes the package lists, fails the build if the installed package
names changed, and then fails it with ``dpkg --compare-versions <installed> ge <fixed>`` if one is still below the
fix. A dated snapshot is a fixed package set, so two builds of
one commit install the same packages; the live archive lists only its newest version, so an exact pin against it
would fail once Ubuntu publishes a later one. This mirrors the named Amazon Linux release of the Lambda images
(``test_lambda_image_named_release_upgrades.py``). Move a version by changing the snapshot timestamps to ones that
list it and the version in the table below, together. A step reads more than one snapshot only when no single one
lists every pinned version at the 7-day release age.

The step is held to its exact command text, in order, with nothing between the commands: the sources entries
written by the one ``printf``, each selection and its empty-selection guard, the package-name record, each
``apt-get`` call up to its ``&&``, the clean-up, the package-name check and the floor loops. It fails only through
the known branches (``|| { ...; exit 1; }``). No option that trusts an unsigned or insecure source, skips a TLS
check, allows a downgrade or changes a held package, and no ``|| true`` or ``exit 0``, may appear in it. No other
instruction of the Dockerfile may change what apt reads or trusts (apt configuration, sources, keyrings).

Read from each Dockerfile instruction by instruction, with continuation lines joined.
"""

import pathlib
import re

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]

# Dockerfile -> (Ubuntu codename of its base, the dated snapshots the step reads, in sources order, and the pins:
# source package, the shell variable its installed binary packages are selected into, the version each is
# upgraded to). apt takes a version from the first entry that lists it.
# The Ubuntu 24.04 images (Isaac Lab, the Cosmos images on their CUDA base and FoundationFlow's runtime stage)
# take the same two updates.
NOBLE_GLIBC_AND_SHADOW = (
    "noble",
    ("20261224T000000Z", "20261218T000000Z"),
    (("glibc", "pkgs", "2.39-0ubuntu8.13"), ("shadow", "shadow_pkgs", "1:4.13+dfsg1-4ubuntu3.4")),
)
PINNED = {
    "backendPipelines/simulation/isaacLabTraining/container/Dockerfile": NOBLE_GLIBC_AND_SHADOW,
    "backendPipelines/genAi/nvidia/gr00t/container/Dockerfile": (
        "jammy",
        ("20261218T000000Z",),
        (("glibc", "pkgs", "2.35-0ubuntu3.19"),),
    ),
    "backendPipelines/genAi/nvidia/cosmos/3/container/Dockerfile": NOBLE_GLIBC_AND_SHADOW,
    "backendPipelines/genAi/nvidia/cosmos/predict/containerv2.5/Dockerfile": NOBLE_GLIBC_AND_SHADOW,
    "backendPipelines/genAi/nvidia/cosmos/reason/container/Dockerfile": NOBLE_GLIBC_AND_SHADOW,
    "backendPipelines/genAi/nvidia/cosmos/transfer/container/Dockerfile": NOBLE_GLIBC_AND_SHADOW,
    # The FoundationFlow image's runtime stage (its CUDA base image); the builder stage is discarded.
    "backendPipelines/genAi/nvidia/foundationflow/container/Dockerfile": NOBLE_GLIBC_AND_SHADOW,
}

SOURCES_FILE = "/tmp/vams-glibc-snapshot.list"
ONLY_THE_SNAPSHOT = f"-o Dir::Etc::SourceList={SOURCES_FILE} -o Dir::Etc::SourceParts=-"
SNAPSHOT_URL = re.compile(r"https://snapshot\.ubuntu\.com/ubuntu/(\d{8}T\d{6}Z)")
# Any URL on the snapshot host, dated or not: selects the step, so an undated one fails the dated-URL check.
SNAPSHOT_HOST = re.compile(r"https?://snapshot\.ubuntu\.com/")

NAMES_BEFORE = "before=\"$(dpkg-query -W -f='${binary:Package}\\n')\" && "
UPDATE_CALL = f"apt-get {ONLY_THE_SNAPSHOT} update && "
# The only prefix an apt-get call may carry (the GR00T image sets it with ENV instead).
INSTALL_ENV = "DEBIAN_FRONTEND=noninteractive "
CLEAN = f"rm -rf /var/lib/apt/lists/* {SOURCES_FILE} && "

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


def _sources_entry(codename, snapshots):
    """The step's first command, exactly: one signed entry per dated snapshot, -security pocket, written to the file."""
    urls = " ".join(f'"https://snapshot.ubuntu.com/ubuntu/{stamp}"' for stamp in snapshots)
    return (
        "RUN printf 'deb [signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] %s "
        f"{codename}-security main\\n' {urls} > {SOURCES_FILE} && "
    )


def _selection(source, var):
    return (
        f"{var}=\"$(dpkg-query -W -f='${{db:Status-Abbrev}} ${{Package}} ${{source:Package}}\\n' "
        f"| awk 'substr($1, 2, 1) == \"i\" && $3 == \"{source}\" {{print $2}}')\" && "
    )


def _empty_selection_fails(var):
    return f'test -n "${var}" && '


def _show_selection(source, var):
    return f'echo "{source} packages: ${var}" && '


def _selections(pins):
    return "".join(
        _selection(source, var) + _empty_selection_fails(var) + _show_selection(source, var)
        for source, var, _ in pins
    )


def _pinned_versions(var, version):
    return f'$(for p in ${var}; do echo "$p={version}"; done)'


def _install_call(pins):
    versions = " ".join(_pinned_versions(var, version) for _, var, version in pins)
    return f"apt-get {ONLY_THE_SNAPSHOT} install -y --no-install-recommends --only-upgrade {versions} && "


def _apt_calls(pins):
    """Both apt-get calls, each whole up to its &&, with the command before them and nothing in between."""
    return (
        re.escape(NAMES_BEFORE + UPDATE_CALL)
        + f"(?:{re.escape(INSTALL_ENV)})?"
        + re.escape(_install_call(pins) + CLEAN)
    )


def _names_fail_branch(pins):
    sources = " and ".join(source for source, _, _ in pins)
    return f'|| {{ echo "the {sources} update changed the installed package names"; exit 1; }}'


def _names_unchanged(pins):
    return (
        "{ test \"$(dpkg-query -W -f='${binary:Package}\\n')\" = \"$before\" " + _names_fail_branch(pins) + "; } && "
    )


def _floor_loop_head(var):
    return f"for p in ${var}; do v=\"$(dpkg-query -W -f='${{Version}}' \"$p\")\"; "


def _floor_branch(version):
    return f'dpkg --compare-versions "$v" ge {version} || {{ echo "$p is $v, below {version}"; exit 1; }}'


def _floor_loops(pins):
    return " && ".join(_floor_loop_head(var) + _floor_branch(version) + "; done" for _, var, version in pins)


@pytest.mark.parametrize("relative", sorted(PINNED))
def test_the_step_reads_dated_security_pockets_and_nothing_else(relative):
    codename, snapshots, pins = PINNED[relative]
    assert len(set(snapshots)) == len(snapshots), f"{relative}: each snapshot is listed once"
    step = _snapshot_step(relative)
    assert SNAPSHOT_URL.findall(step) == list(snapshots) and len(SNAPSHOT_HOST.findall(step)) == len(snapshots), (
        f"{relative}: the step must read exactly the dated snapshots {list(snapshots)} (YYYYMMDDTHHMMSSZ)"
    )
    assert step.startswith(_sources_entry(codename, snapshots)), (
        f"{relative}: the step must open with exactly one signed {codename}-security main entry per snapshot "
        f"written to {SOURCES_FILE}"
    )
    assert step.count("printf") == 1 and step.count(SOURCES_FILE) == 4, (
        f"{relative}: the sources file is written once, by the one printf, then only read by the two apt-get "
        "calls and removed"
    )
    assert step.count("apt-get") == 2 and re.search(_apt_calls(pins), step), (
        f"{relative}: the step runs exactly `{UPDATE_CALL}` and `{_install_call(pins)}`, each whole up to its "
        f"&&, with no other option or prefix than `{INSTALL_ENV.strip()}` on the install"
    )


@pytest.mark.parametrize("relative", sorted(PINNED))
def test_the_step_has_no_weakening_option(relative):
    step = _snapshot_step(relative)
    found = [name for name, pattern in WEAKENING.items() if pattern.search(step)]
    assert not found, f"{relative}: the snapshot step must not contain {found}"


@pytest.mark.parametrize("relative", sorted(PINNED))
def test_the_step_fails_only_through_its_known_branches(relative):
    _, _, pins = PINNED[relative]
    step = _snapshot_step(relative)
    branches = 1 + len(pins)
    assert step.count("||") == branches and _names_fail_branch(pins) in step, (
        f"{relative}: the only `||` in the step are the package-name check's and each floor's failing branch"
    )
    assert all(_floor_branch(version) in step for _, _, version in pins), (
        f"{relative}: every pinned version has its floor's failing branch"
    )
    assert step.count("exit") == branches and step.count("exit 1;") == branches, (
        f"{relative}: the step exits only through `exit 1` in those branches"
    )


@pytest.mark.parametrize("relative", sorted(PINNED))
def test_every_installed_package_of_each_pin_is_upgraded_to_the_exact_version_and_checked(relative):
    _, _, pins = PINNED[relative]
    step = _snapshot_step(relative)
    for source, var, version in pins:
        assert _selection(source, var) in step, (
            f"{relative}: the selection must be every installed package of source {source}, whatever its want flag"
        )
        assert _empty_selection_fails(var) in step, f"{relative}: an empty {source} selection must fail the build"
        assert _pinned_versions(var, version) in step, (
            f"{relative}: each {source} package must be installed at exactly {version}"
        )
        assert _floor_loop_head(var) + _floor_branch(version) + "; done" in step, (
            f"{relative}: each {source} package must be checked against {version}"
        )
    assert '$1 == "ii"' not in step, f"{relative}: a held (hi) package must not drop out of a selection"
    assert NAMES_BEFORE in step and _names_unchanged(pins) in step, (
        f"{relative}: the step must fail when the installed package names change"
    )
    assert step.endswith(_floor_loops(pins)), (
        f"{relative}: the step must end with the floor loops over the selected packages, exactly: "
        f"`{_floor_loops(pins)}`"
    )
    order = [step.index(_selection(source, var)) for source, var, _ in pins] + [
        step.index(NAMES_BEFORE),
        step.index("install -y"),
        step.index("rm -rf /var/lib/apt/lists/*"),
        step.index(_names_unchanged(pins)),
        step.index(_floor_loop_head(pins[0][1])),
    ]
    assert order == sorted(order), f"{relative}: select, guard, record names, install, clean, compare, check"


@pytest.mark.parametrize("relative", sorted(PINNED))
def test_the_step_is_exactly_these_commands_in_this_order(relative):
    codename, snapshots, pins = PINNED[relative]
    step = _snapshot_step(relative)
    whole = (
        re.escape(_sources_entry(codename, snapshots) + _selections(pins))
        + _apt_calls(pins)
        + re.escape(_names_unchanged(pins) + _floor_loops(pins))
    )
    assert re.fullmatch(whole, step), (
        f"{relative}: the snapshot step must be exactly the commands this test names, in order, with nothing "
        "added between them"
    )


@pytest.mark.parametrize("relative", sorted(PINNED))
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
