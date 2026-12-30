#!/usr/bin/env python3
# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Check that each Image to 3D image's hashed exports can be installed together, before any image is built.

The Dockerfiles install the exports with ``pip install --require-hashes --no-deps`` and then run ``pip check``,
which reads every installed package's declared requirements. ``uv lock`` does not catch everything ``pip check``
does: an ``override-dependencies`` entry replaces a package's declared requirement while locking, so a lock can
hold a version a locked package declares it cannot use (Pillow 13 beside a gradio that requires pillow<11), and
the image build then fails at ``pip check`` in CodeBuild. This check resolves the three exports of each image
together with the packages' real metadata (the image's Python version and Linux platform, the image's PyTorch index)
and fails on any conflict, so the same mistake fails in CI.

The resolution is a hash-checked dry-run install (``uv pip install --dry-run --require-hashes`` into an empty
scratch target), not ``uv pip compile``, which ignores ``--hash`` pins. A source distribution the resolution has to
build for its metadata is therefore checked against the lock's hash before it is built, and the build backend it is
built with (setuptools, wheel and the like) is held to the image's hashed ``requirements-build.lock`` through
``--build-constraints``. A file whose hash is not in the lock fails the check and is never run. A wheel is only read
for its metadata here, so nothing from it runs; its hash is checked when the image installs it. The dependency lists
an image's ``pyproject.toml`` declares for a package (``[[tool.uv.dependency-metadata]]``, which the lock was resolved
with) are passed through a scratch ``uv.toml``, so the check reads the same lists the lock did.

Usage: check_resolvable.py [<locks/<model> directory> ...]   (default: every image under locks/)
Needs ``uv`` on PATH and network access to PyPI and download.pytorch.org. A run that cannot reach them is retried
once and then reported as not checked, never as a conflict. Standard library only.
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile

LOCKS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXPORTS = ("requirements-build.lock", "requirements.lock", "requirements-gpl.lock")
# The export that pins the build backends with hashes; it also constrains the builds of source distributions.
BUILD_EXPORT = "requirements-build.lock"
# The oldest glibc of the image bases (Ubuntu 22.04, glibc 2.35; the others are Ubuntu 24.04 and Debian 12).
PLATFORM = "x86_64-manylinux_2_35"
# An override that holds a package at a version another locked package declares it cannot use, and that the image's
# build knowingly allows as one unmet line in its `pip check` step (Dockerfile.sam3d: gradio 5.49.0 requires
# pillow<12, the lock holds 13.0.0). The resolution below applies exactly these, so that line is the only conflict it
# tolerates; any other conflict still fails. Adding an entry needs the matching allowed line in the Dockerfile.
ALLOWED_UNMET_OVERRIDES = {"sam3d": ("pillow==13.0.0",)}
# uv's message when the exports cannot be installed together.
NO_SOLUTION = "No solution found"
# uv's message when a downloaded file does not match any of the lock's hashes for it.
HASH_MISMATCH = "Hash mismatch"
# uv's causes when PyPI or the PyTorch index cannot be reached. uv retries these itself before it reports them.
NETWORK_ERRORS = (
    "dns error",
    "client error (Connect)",
    "tcp connect error",
    "operation timed out",
    "error sending request",
    "Request failed after",
    "server error (5",
    "429 Too Many Requests",
    "Connection reset",
    "Connection refused",
    "Network connectivity is disabled",
)


def image_dirs(root=LOCKS_DIR):
    """Every ``locks/<model>`` directory that holds a pyproject.toml and the main export."""
    out = []
    for name in sorted(os.listdir(root)):
        path = os.path.join(root, name)
        if os.path.isfile(os.path.join(path, "pyproject.toml")) and os.path.isfile(
                os.path.join(path, "requirements.lock")):
            out.append(path)
    return out


def python_version(pyproject_text):
    """The lowest Python ``X.Y`` the image's ``requires-python`` allows (``>=3.11,<3.11.5`` gives 3.11)."""
    match = re.search(r'^requires-python\s*=\s*"[^"]*?>=\s*(\d+)\.(\d+)', pyproject_text, re.M)
    if not match:
        raise ValueError("pyproject.toml has no requires-python lower bound")
    return f"{match.group(1)}.{match.group(2)}"


def index_urls(pyproject_text):
    """The ``[[tool.uv.index]]`` URLs (the image's PyTorch index)."""
    return re.findall(r'^\[\[tool\.uv\.index\]\][^\[]*?^url\s*=\s*"([^"]+)"', pyproject_text, re.M | re.S)


def dependency_metadata(pyproject_text):
    """The image's ``[[tool.uv.dependency-metadata]]`` tables as ``uv.toml`` text (``[[dependency-metadata]]``),
    or an empty string when it declares none."""
    blocks = re.findall(r'^\[\[tool\.uv\.dependency-metadata\]\]\n(.*?)(?=^\[|\Z)', pyproject_text, re.M | re.S)
    return "".join("[[dependency-metadata]]\n" + body.rstrip() + "\n\n" for body in blocks)


def override_text(image_dir, pins):
    """The override file for ``pins`` (``name==version``): each pin's hashed lines from the image's main export, since
    ``--require-hashes`` wants a hash on every requirement, an override included."""
    export = open(os.path.join(image_dir, "requirements.lock"), encoding="utf-8").read()
    out = []
    for pin in pins:
        match = re.search(r"^" + re.escape(pin) + r"\b.*?(?=^\S|\Z)", export, re.M | re.S)
        if not match:
            raise ValueError(f"{pin} is not in {image_dir}/requirements.lock")
        out.append(match.group(0).rstrip() + "\n")
    return "".join(out)


def resolve_command(image_dir, target, uv="uv", config_file=None, override_file=None):
    """The hash-checked dry-run install of the image's exports into the empty ``target`` directory, with the
    image's dependency metadata from ``config_file`` when it declares any and the overrides in ``override_file``
    (``ALLOWED_UNMET_OVERRIDES``) when it has any."""
    text = open(os.path.join(image_dir, "pyproject.toml"), encoding="utf-8").read()
    cmd = [uv, "pip", "install"]
    if config_file:
        cmd += ["--config-file", config_file]
    if override_file:
        cmd += ["--override", override_file]
    cmd += ["--dry-run", "--require-hashes", "--quiet", "--target", target,
           "--python-version", python_version(text), "--python-platform", PLATFORM,
           "--index-strategy", "unsafe-best-match"]
    for url in index_urls(text):
        cmd += ["--extra-index-url", url]
    build_lock = os.path.join(image_dir, BUILD_EXPORT)
    if os.path.isfile(build_lock):
        cmd += ["--build-constraints", build_lock]
    for name in EXPORTS:
        path = os.path.join(image_dir, name)
        if os.path.isfile(path):
            cmd += ["-r", path]
    return cmd


def classify(returncode, message):
    """``ok``, ``conflict`` (the exports cannot be installed together), ``hash`` (a file the resolution downloaded
    does not match the lock's hash), ``network`` (an index could not be reached) or ``error`` (any other uv failure,
    such as a 404 on a pinned wheel URL)."""
    if returncode == 0:
        return "ok"
    if NO_SOLUTION in message:
        return "conflict"
    if HASH_MISMATCH in message:
        return "hash"
    if "client error (4" in message and "429" not in message:
        return "error"
    if any(text in message for text in NETWORK_ERRORS):
        return "network"
    return "error"


def resolve(image_dir, uv="uv", attempts=2, run=subprocess.run):
    """``(status, message)`` for one image (``classify``). An unreachable index is tried ``attempts`` times."""
    metadata = dependency_metadata(open(os.path.join(image_dir, "pyproject.toml"), encoding="utf-8").read())
    for _ in range(attempts):
        scratch = tempfile.mkdtemp(prefix="check-resolvable-")
        try:
            config_file = None
            if metadata:
                config_file = os.path.join(scratch, "uv.toml")
                with open(config_file, "w", encoding="utf-8") as handle:
                    handle.write(metadata)
            override_file = None
            overrides = ALLOWED_UNMET_OVERRIDES.get(os.path.basename(os.path.normpath(image_dir)))
            if overrides:
                override_file = os.path.join(scratch, "overrides.txt")
                with open(override_file, "w", encoding="utf-8") as handle:
                    handle.write(override_text(image_dir, overrides))
            target = os.path.join(scratch, "target")
            result = run(resolve_command(image_dir, target, uv, config_file, override_file),
                         capture_output=True, text=True)
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
        message = (result.stderr or result.stdout).strip()
        status = classify(result.returncode, message)
        if status != "network":
            break
    return status, message


def main(argv):
    uv = shutil.which("uv")
    if uv is None:
        print("uv is not on PATH", file=sys.stderr)
        return 2
    dirs = argv or image_dirs()
    failed = 0
    for image_dir in dirs:
        status, message = resolve(image_dir, uv)
        name = os.path.basename(os.path.normpath(image_dir))
        if status == "ok":
            print(f"ok   {name}")
            continue
        failed += 1
        if status == "conflict":
            print(f"FAIL {name}: the exports cannot be installed together (the image's pip check would fail):")
        elif status == "hash":
            print(f"FAIL {name}: a downloaded file does not match the lock's hash (it was not built or run):")
        elif status == "network":
            print(f"NOT CHECKED {name}: PyPI or the PyTorch index could not be reached:")
        else:
            print(f"FAIL {name}: the hash-checked dry-run install failed:")
        print(message)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
