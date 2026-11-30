#!/usr/bin/env python3
# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Check that each Image to 3D image's hashed exports can be installed together, before any image is built.

The Dockerfiles install the exports with ``pip install --require-hashes --no-deps`` and then run ``pip check``,
which reads every installed package's declared requirements. ``uv lock`` does not catch everything ``pip check``
does: an ``override-dependencies`` entry replaces a package's declared requirement while locking, so a lock can
hold a version a locked package declares it cannot use (Pillow 13 beside a gradio that requires pillow<11), and
the image build then fails at ``pip check`` in CodeBuild. This check resolves the three exports of each image
together with the packages' real metadata (``uv pip compile``, the image's Python version and Linux platform, the
image's PyTorch index) and fails on any conflict, so the same mistake fails in CI.

Usage: check_resolvable.py [<locks/<model> directory> ...]   (default: every image under locks/)
Needs ``uv`` on PATH and network access to PyPI and download.pytorch.org. A run that cannot reach them is retried
once and then reported as not checked, never as a conflict. Standard library only.
"""

import os
import re
import shutil
import subprocess
import sys

LOCKS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXPORTS = ("requirements-build.lock", "requirements.lock", "requirements-gpl.lock")
# The oldest glibc of the image bases (Ubuntu 22.04, glibc 2.35; the others are Ubuntu 24.04 and Debian 12).
PLATFORM = "x86_64-manylinux_2_35"
# uv's message when the exports cannot be installed together.
NO_SOLUTION = "No solution found"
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


def compile_command(image_dir, uv="uv"):
    text = open(os.path.join(image_dir, "pyproject.toml"), encoding="utf-8").read()
    cmd = [uv, "pip", "compile", "--quiet", "--no-header", "--python-version", python_version(text),
           "--python-platform", PLATFORM, "--index-strategy", "unsafe-best-match", "-o", os.devnull]
    for url in index_urls(text):
        cmd += ["--extra-index-url", url]
    for name in EXPORTS:
        path = os.path.join(image_dir, name)
        if os.path.isfile(path):
            cmd.append(path)
    return cmd


def classify(returncode, message):
    """``ok``, ``conflict`` (the exports cannot be installed together), ``network`` (an index could not be
    reached) or ``error`` (any other uv failure, such as a 404 on a pinned wheel URL)."""
    if returncode == 0:
        return "ok"
    if NO_SOLUTION in message:
        return "conflict"
    if "client error (4" in message and "429" not in message:
        return "error"
    if any(text in message for text in NETWORK_ERRORS):
        return "network"
    return "error"


def resolve(image_dir, uv="uv", attempts=2, run=subprocess.run):
    """``(status, message)`` for one image (``classify``). An unreachable index is tried ``attempts`` times."""
    for _ in range(attempts):
        result = run(compile_command(image_dir, uv), capture_output=True, text=True)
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
        elif status == "network":
            print(f"NOT CHECKED {name}: PyPI or the PyTorch index could not be reached:")
        else:
            print(f"FAIL {name}: uv pip compile failed:")
        print(message)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
