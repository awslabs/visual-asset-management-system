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
instruction by instruction, with continuation lines joined. Each ``dnf``, ``microdnf`` or ``yum`` command of a
``RUN`` is checked, in shell form or exec form (``RUN ["dnf", ...]``) and also behind ``env``, ``sh -c`` or
``bash -c``: every upgrade command must name a dated release and at least one package by its exact name, any
other command that sets ``--releasever`` (an ``install``, say) must name a dated one, and an option this check
does not know, written before the command word, fails the check instead of being read as the command. Only
simple commands are read: not a ``RUN`` heredoc, a subshell, an ``if`` or ``{ }`` block, a shell option before
``-c`` (``sh -o pipefail -c``), or other wrappers such as ``nice``, ``timeout`` or ``xargs``. The Debian images
are held to their own rule
(``preview/3dThumbnail/container/tests/test_thumbnail_dockerfile_security_updates.py``).
"""

import json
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

# The packages each image upgrades by name: those it has installed whose Amazon Linux 2023 security update is in
# the named release. A package dropped from an image's list, or an advisory package an image's list misses, fails
# the check.
_COMMON_UPGRADES = {
    "rpm", "rpm-libs", "glibc", "glibc-common", "glibc-langpack-en", "glibc-minimal-langpack", "gpgme", "krb5-libs",
    "sqlite-libs", "libyaml",
}
REQUIRED_UPGRADES = {
    "backendPipelines/conversion/3dBasic/lambdaContainer/Dockerfile": _COMMON_UPGRADES,
    "backendPipelines/preview/3dThumbnail/container/Dockerfile.lambda":
        _COMMON_UPGRADES | {"xorg-x11-server-Xvfb", "xorg-x11-server-common", "libfontenc", "expat", "shadow-utils"},
    "backendPipelines/system/genAiMetadata/containers/blender/Dockerfile":
        _COMMON_UPGRADES | {"dbus-libs", "expat", "shadow-utils"},
    "backendPipelines/system/genAiMetadata/containers/media/Dockerfile": _COMMON_UPGRADES | {"shadow-utils"},
}

# The oldest Amazon Linux 2023 release each image may upgrade from: the first release that carries the fixed
# package the image's list names for its latest advisory (shadow-utils 2:4.9-12.amzn2023.0.5, ALAS2023-2026-3631,
# in all three lists; the release also carries expat 2.11.0-1.amzn2023.0.1, ALAS2023-2026-3614, which the
# thumbnail and Blender lists name). A release moved back below it installs the old package again with the
# package still named.
MINIMUM_RELEASES = {
    "backendPipelines/preview/3dThumbnail/container/Dockerfile.lambda": "2023.12.20261215",
    "backendPipelines/system/genAiMetadata/containers/blender/Dockerfile": "2023.12.20261215",
    "backendPipelines/system/genAiMetadata/containers/media/Dockerfile": "2023.12.20261215",
}

PACKAGE_MANAGERS = ("dnf", "microdnf", "yum")
UPGRADE_COMMANDS = ("upgrade", "update", "upgrade-minimal", "update-minimal", "distro-sync", "dsync")
# `update` is dnf's alias of `upgrade`; the other forms can downgrade or leave packages behind.
ALLOWED_VERBS = ("upgrade", "update")
DATED_RELEASE = re.compile(r"^2023\.\d+\.\d{8}$")
PACKAGE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
SHELLS = ("sh", "bash", "dash", "ash")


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


# dnf, microdnf and yum options that take a value as the next word when written without `=` (`--releasever 2023...`,
# `-c dnf.conf`). Their value is never read as the command or as a package name.
VALUE_OPTIONS = {
    "--releasever", "--setopt", "-c", "--config", "--installroot", "--repo", "--repoid", "--enablerepo",
    "--disablerepo", "-x", "--exclude", "--forcearch", "-d", "--debuglevel", "-e", "--errorlevel", "--rpmverbosity",
    "--color", "--destdir", "--downloaddir", "--comment", "--advisory", "--advisories", "--cve", "--cves", "--bz",
    "--bzs", "--sec-severity", "--secseverity", "--setvar", "--disableplugin", "--enableplugin", "--repofrompath",
    "-R", "--randomwait", "--disableexcludes", "--disableexcludepkgs", "--excludepkgs", "--includepkgs",
}

# Options that take no value. With VALUE_OPTIONS they are every option this check accepts before the command word;
# any other option there could be one whose value is the next word, which would then be read as the command.
FLAG_OPTIONS = {
    "-y", "--assumeyes", "--assumeno", "-q", "--quiet", "-v", "--verbose", "-C", "--cacheonly", "--nodocs",
    "--refresh", "--best", "--nobest", "--allowerasing", "--skip-broken", "--noautoremove", "--nogpgcheck",
    "--noplugins", "--security", "--bugfix", "--enhancement", "--newpackage", "--downloadonly", "--obsoletes",
    "--skip-unavailable", "-4", "-6",
}


def parse(words):
    """(verb, releasevers, arguments, unknown) of one package-manager command. Options and their values may come
    before or after the verb; the verb is the first word that is neither an option nor an option's value.
    ``unknown`` lists the options before the verb that are in neither VALUE_OPTIONS nor FLAG_OPTIONS."""
    verb, releases, arguments, unknown, i = None, [], [], [], 1
    while i < len(words):
        word = words[i]
        if word.startswith("-"):
            name, _, inline = word.partition("=")
            value = inline if inline else None
            if name in VALUE_OPTIONS and not inline:
                value = words[i + 1] if i + 1 < len(words) else ""
                i += 1
            elif verb is None and name not in VALUE_OPTIONS and name not in FLAG_OPTIONS:
                unknown.append(name)
            if name == "--releasever":
                releases.append(value or "")
        elif verb is None:
            verb = word
        else:
            arguments.append(word)
        i += 1
    return verb, releases, arguments, unknown


def _unwrap(words):
    """The commands one simple command runs: ``env`` (with its options and assignments) and ``exec`` are
    stripped, and the script of ``sh -c`` / ``bash -c`` is split into its own commands."""
    while words:
        name = pathlib.PurePath(words[0]).name
        if name == "env":
            i = 1
            while i < len(words) and (words[i].startswith("-") or "=" in words[i]):
                i += 2 if words[i] in ("-u", "--unset", "-C", "--chdir") else 1
            words = words[i:]
        elif name == "exec":
            words = words[1:]
        elif name in SHELLS:
            for j in range(1, len(words)):
                word = words[j]
                if not word.startswith("-"):
                    break
                if not word.startswith("--") and "c" in word[1:]:
                    script = words[j + 1] if j + 1 < len(words) else ""
                    return [inner for command in _shell_commands(script) for inner in _unwrap(command)]
            return [words]
        else:
            return [words]
    return []


def run_commands(run):
    """Every simple command of a RUN instruction, shell form or exec form, with wrappers unwrapped."""
    body = run[len("RUN "):].lstrip()
    while body.startswith("--"):  # RUN --mount=... --network=...
        body = body.partition(" ")[2].lstrip()
    commands = None
    if body.startswith("["):
        try:
            exec_form = json.loads(body)
        except ValueError:
            exec_form = None  # not valid JSON: Docker runs it in a shell
        if isinstance(exec_form, list) and all(isinstance(word, str) for word in exec_form):
            commands = [exec_form] if exec_form else []
    if commands is None:
        commands = _shell_commands(body)
    return [inner for command in commands for inner in _unwrap(command)]


def package_manager_commands(run):
    """Each dnf, microdnf or yum command of a RUN instruction, as its list of words."""
    return [words for words in run_commands(run) if pathlib.PurePath(words[0]).name in PACKAGE_MANAGERS]


def upgrade_commands(run):
    """Each package-manager upgrade command of a RUN instruction, as its list of words."""
    return [words for words in package_manager_commands(run) if parse(words)[0] in UPGRADE_COMMANDS]


def problems(words):
    """Why one package-manager command breaks the rule (empty when it does not). Any command: no unknown option
    before the command word, and every --releasever a dated release. An upgrade command: also a by-name upgrade
    from exactly one dated release."""
    verb, releases, names, unknown = parse(words)
    found = [f"{name} before the command is not an option this check knows; its value could be read as the command"
             for name in unknown]
    if verb not in UPGRADE_COMMANDS:
        found += [f"--releasever={release!r} is not a dated release 2023.<n>.<yyyymmdd>"
                  for release in releases if not DATED_RELEASE.match(release)]
        return found
    if verb not in ALLOWED_VERBS:
        found.append(f"{verb} is not a plain upgrade (it may downgrade or skip packages)")
    if len(releases) != 1 or not DATED_RELEASE.match(releases[0]):
        found.append(f"needs exactly one --releasever=2023.<n>.<yyyymmdd>, has {releases}")
    if not names:
        found.append("names no package (a blanket upgrade)")
    found += [f"{name!r} is not an exact package name" for name in names if not PACKAGE_NAME.match(name)]
    return found


def _release_order(release):
    """A dated release 2023.<n>.<yyyymmdd> as numbers, so 2023.12.20261210 sorts after 2023.12.20261209."""
    return tuple(int(part) for part in release.split("."))


def _lambda_dockerfiles():
    files = []
    for base in SEARCH_DIRS:
        for path in base.rglob("Dockerfile*"):
            if path.is_file() and any(LAMBDA_BASE.match(i) for i in _instructions(path.read_text(encoding="utf-8"))):
                files.append(path)
    return sorted(files)


def _upgrades_in(text):
    runs = [i for i in _instructions(text) if i.startswith("RUN ")]
    return [words for run in runs for words in upgrade_commands(run)]


def _upgrades(path):
    return _upgrades_in(path.read_text(encoding="utf-8"))


def _package_manager_commands_in(text):
    runs = [i for i in _instructions(text) if i.startswith("RUN ")]
    return [words for run in runs for words in package_manager_commands(run)]


@pytest.mark.unit
class TestLambdaImagesUpgradeByNameFromANamedRelease:
    def test_the_search_finds_the_lambda_images(self):
        found = {str(p.relative_to(REPO_ROOT)) for p in _lambda_dockerfiles()}
        assert EXPECTED_UPGRADING <= found, sorted(EXPECTED_UPGRADING - found)

    @pytest.mark.parametrize("relative", sorted(EXPECTED_UPGRADING))
    def test_each_image_keeps_its_named_release_upgrade(self, relative):
        assert _upgrades(REPO_ROOT / relative), f"{relative} no longer has a dnf upgrade"

    @pytest.mark.parametrize("relative", sorted(EXPECTED_UPGRADING))
    def test_each_image_upgrades_its_advisory_packages_by_name(self, relative):
        named = {name for words in _upgrades(REPO_ROOT / relative) for name in parse(words)[2]}
        missing = sorted(REQUIRED_UPGRADES[relative] - named)
        assert not missing, f"{relative} does not upgrade {missing} by name"

    @pytest.mark.parametrize("relative", sorted(MINIMUM_RELEASES))
    def test_each_image_upgrades_from_its_minimum_release_or_later(self, relative):
        releases = [release for words in _upgrades(REPO_ROOT / relative) for release in parse(words)[1]]
        assert releases, f"{relative} names no release"
        floor = MINIMUM_RELEASES[relative]
        below = [release for release in releases
                 if not DATED_RELEASE.match(release) or _release_order(release) < _release_order(floor)]
        assert not below, f"{relative} upgrades from {below}, older than {floor}"

    def test_every_upgrade_names_a_dated_release_and_its_packages(self):
        bad = {}
        for path in _lambda_dockerfiles():
            for words in _package_manager_commands_in(path.read_text(encoding="utf-8")):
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
        # The option value written as the next word, before the verb.
        "RUN dnf --releasever latest upgrade -y rpm rpm-libs",
        "RUN dnf -y --releasever 2023.12.20261127 upgrade",
        "RUN dnf --setopt install_weak_deps=0 --releasever 2023.12.20261127 distro-sync rpm",
        "RUN dnf --releasever 2023.12.20261127 --releasever 2023.12.20261204 upgrade -y rpm",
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

    @pytest.mark.parametrize("run", [
        "RUN dnf --releasever 2023.12.20261127 upgrade -y rpm rpm-libs",
        "RUN dnf -y --setopt install_weak_deps=0 --releasever 2023.12.20261127 upgrade rpm",
        "RUN dnf upgrade -y rpm --releasever 2023.12.20261127 rpm-libs",
    ])
    def test_a_release_value_written_as_the_next_word_is_read(self, run):
        """`--releasever <value>` before or after the verb is the release, never the verb or a package name."""
        commands = upgrade_commands(run)
        assert len(commands) == 1, run
        assert problems(commands[0]) == [], run
        assert parse(commands[0])[1] == ["2023.12.20261127"]

    @pytest.mark.parametrize("run", [
        # A wrapper in front of the package manager.
        'RUN sh -c "dnf upgrade -y"',
        "RUN bash -c 'dnf install -y tar && dnf upgrade -y --releasever=latest rpm'",
        "RUN /bin/sh -ec 'dnf upgrade -y rpm'",
        "RUN env dnf upgrade -y",
        "RUN env -i PATH=/usr/bin:/bin LANG=C dnf upgrade -y --releasever=latest rpm",
        "RUN exec dnf upgrade -y",
        # Exec form.
        'RUN ["dnf", "upgrade", "-y", "--releasever=latest"]',
        'RUN ["/usr/bin/dnf", "upgrade", "-y", "rpm"]',
        'RUN ["/bin/sh", "-c", "dnf upgrade -y && dnf clean all"]',
        # A value option written as two words before the verb.
        "RUN dnf --disableplugin priorities upgrade -y",
        "RUN dnf --repofrompath extra,/repo -y upgrade --releasever=latest rpm",
        "RUN dnf -R 1 upgrade -y rpm",
        # An option the check does not know, before the verb.
        "RUN dnf --some-new-option value upgrade -y --releasever=2023.12.20261127 rpm",
        # A floating release without an upgrade verb.
        "RUN dnf install -y --releasever=latest rpm rpm-libs",
        "RUN microdnf install --releasever 2023.12 rpm",
        "RUN yum reinstall -y --releasever=latest rpm",
        # RUN flags before the command.
        "RUN --mount=type=cache,target=/var/cache/dnf dnf upgrade -y",
    ])
    def test_a_wrapped_exec_form_or_non_upgrade_floating_command_is_refused(self, run):
        commands = package_manager_commands(run)
        assert commands, run
        assert any(problems(words) for words in commands), run

    @pytest.mark.parametrize("run", [
        "RUN sh -c 'dnf install -y tar && dnf upgrade -y --releasever=2023.12.20261127 rpm rpm-libs'",
        "RUN env LANG=C dnf upgrade -y --releasever=2023.12.20261127 rpm",
        'RUN ["dnf", "upgrade", "-y", "--releasever=2023.12.20261127", "rpm", "rpm-libs"]',
        'RUN ["/bin/bash", "-c", "dnf upgrade -y --releasever=2023.12.20261127 rpm"]',
        "RUN dnf --disableplugin priorities upgrade -y --releasever=2023.12.20261127 rpm",
        "RUN dnf install -y --releasever=2023.12.20261127 rpm",
        "RUN dnf install -y --nodocs --setopt=install_weak_deps=0 mesa-libGL && dnf clean all",
        "RUN --mount=type=cache,target=/var/cache/dnf dnf upgrade -y --releasever=2023.12.20261127 rpm",
    ])
    def test_the_same_forms_pass_with_a_named_release(self, run):
        """Controls for the refused forms above: each is read, and passes when it follows the rule."""
        commands = package_manager_commands(run)
        assert commands, run
        assert all(problems(words) == [] for words in commands), run

    def test_a_shell_without_c_is_not_unwrapped(self):
        """`sh script.sh` runs a file this check cannot read; it is not a package-manager command."""
        assert package_manager_commands("RUN sh /tmp/install.sh") == []
        assert package_manager_commands('RUN ["bash", "/tmp/install.sh"]') == []

    @pytest.mark.parametrize("replacement", [
        "dnf upgrade -y --releasever=latest rpm rpm-libs",
        "dnf upgrade -y",
        "dnf distro-sync -y --releasever=2023.12.20261127 rpm rpm-libs",
        "dnf --releasever latest upgrade -y rpm rpm-libs",
        "dnf --releasever 2023.12.20261127 upgrade -y",
        "sh -c 'dnf upgrade -y'",
        "env dnf upgrade -y --releasever=latest rpm rpm-libs",
        "dnf install -y --releasever=latest rpm rpm-libs",
        "dnf --disableplugin priorities upgrade -y",
        "dnf --some-new-option value upgrade -y --releasever=2023.12.20261127 rpm rpm-libs",
    ])
    def test_a_mutated_image_upgrade_is_refused(self, replacement):
        """Mutation check on a real image: the media Dockerfile's upgrade, rewritten to each refused form, fails
        the rule, and the unmutated file passes, so the rule reads the file as the build runs it."""
        path = REPO_ROOT / "backendPipelines/system/genAiMetadata/containers/media/Dockerfile"
        text = path.read_text(encoding="utf-8")
        original = ("dnf upgrade -y --releasever=2023.12.20261215 rpm rpm-libs glibc glibc-common glibc-langpack-en "
                    "glibc-minimal-langpack gpgme krb5-libs sqlite-libs libyaml shadow-utils")
        assert text.count(original) == 1
        assert all(problems(words) == [] for words in _package_manager_commands_in(text))
        mutated = _package_manager_commands_in(text.replace(original, replacement))
        assert mutated, replacement
        assert any(problems(words) for words in mutated), replacement

    def test_an_install_is_not_read_as_an_upgrade(self):
        assert upgrade_commands("RUN dnf install -y --setopt=install_weak_deps=0 mesa-libGL && dnf clean all") == []
