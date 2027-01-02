#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The hashed lock leaves the Isaac Lab base image's packages alone (issue #1669, finding R5-1).

``requirements.lock`` is resolved against ``base-constraints.txt``, the frozen package set of the
digest-pinned base image, so a build adds only what the base lacks and never changes a package NVIDIA
ships (numpy, pillow and others). The one exception is ``BASE_IMAGE_SECURITY_MOVES``: a base-image package
the lock moves on purpose for a security fix, named with the version it takes.
"""

import os
import re

_CONTAINER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s\\;]+)", re.MULTILINE)

# certifi 2026.7.22, which the base image ships, still holds the emSign root certificates whose intermediate
# keys were compromised (GHSA-6q48-6c7w-9gw2, fixed in 2026.10.18), and botocore reads certifi's bundle for the
# job's AWS calls. certifi is a CA bundle with no compiled code, so the move changes nothing else in the base.
# Remove the entry once base-constraints.txt (a newer base image) ships a fixed certifi.
BASE_IMAGE_SECURITY_MOVES = {"certifi": "2026.11.20"}


def _norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def _read(name):
    with open(os.path.join(_CONTAINER_DIR, name), encoding="utf-8") as handle:
        return handle.read()


def _pins(text):
    return {_norm(name): version for name, version in _PIN.findall(text)}


def _base_with_security_moves():
    return {**_pins(_read("base-constraints.txt")), **BASE_IMAGE_SECURITY_MOVES}


def test_lock_does_not_change_a_package_the_base_image_ships():
    constraints = _base_with_security_moves()
    lock = _pins(_read("requirements.lock"))
    assert constraints and lock
    changed = {
        name: (constraints[name], version)
        for name, version in lock.items()
        if name in constraints and constraints[name] != version
    }
    assert not changed, f"lock pins differ from the base image (base, lock): {changed}"


def _version_key(version):
    # shortcut: compares the numeric parts only, which orders certifi's date versions (2026.7.22 < 2026.11.20);
    # use packaging.version if a move ever names a pre-release or local version.
    return tuple(int(part) for part in re.findall(r"\d+", version))


def test_each_security_move_is_a_base_package_the_lock_moves():
    base = _pins(_read("base-constraints.txt"))
    lock = _pins(_read("requirements.lock"))
    for name, version in BASE_IMAGE_SECURITY_MOVES.items():
        assert name in base, f"{name} is not a base image package; drop it from BASE_IMAGE_SECURITY_MOVES"
        # A newer base image that ships this version or a later one makes the move stale: holding it would
        # downgrade the package below the base's own version.
        assert _version_key(version) > _version_key(base[name]), (
            f"the base image ships {name} {base[name]}, not older than the move's {version}; drop the entry"
        )
        assert lock.get(name) == version


def test_lock_adds_the_direct_dependencies():
    lock = _pins(_read("requirements.lock"))
    direct = re.search(r"^dependencies = \[(.*?)^\]", _read("pyproject.toml"), re.MULTILINE | re.DOTALL).group(1)
    names = _pins("\n".join(re.findall(r'"([^"]+)"', direct)))
    assert names
    for name in names:
        assert name in lock


def test_pyproject_constraints_equal_the_base_constraints():
    """uv reads constraint-dependencies from pyproject.toml, so the list is a copy of base-constraints.txt,
    with the security moves applied."""
    block = re.search(r"^constraint-dependencies = \[(.*?)^\]", _read("pyproject.toml"), re.MULTILINE | re.DOTALL).group(1)
    copied = _pins("\n".join(re.findall(r'"([^"]+)"', block)))
    assert copied == _base_with_security_moves()


def test_constraints_header_digest_matches_the_dockerfile():
    dockerfile = _read("Dockerfile")
    digest = re.search(r"^ARG ISAAC_LAB_DIGEST=(sha256:[0-9a-f]{64})$", dockerfile, re.MULTILINE).group(1)
    header = _read("base-constraints.txt").split("\n\n")[0]
    assert f"Base image digest: {digest}" in header
    # The regeneration command must pull the base by digest: a re-pointed tag would freeze a different
    # image than the header names.
    command = re.search(r"^# Command: (.+)$", header, re.MULTILINE).group(1)
    assert f"@{digest}" in command
