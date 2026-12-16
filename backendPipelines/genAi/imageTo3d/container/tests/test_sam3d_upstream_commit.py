#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The SAM 3D Objects driver's ``upstreamCommit``, read from the commit file the image build writes.

The job runs as uid 10000 on the root-owned clone at ``/opt/sam3d``, and git refuses a repository
owned by another user, so ``git rev-parse HEAD`` at run time returned "dubious ownership" instead of
the commit (#2420). ``Dockerfile.sam3d`` already writes the checked commit to
``/opt/sam3d/VAMS_UPSTREAM_COMMIT``; the driver reads that file first. ``upstream_commit`` is Python
held in a string inside the adapter, so it is compiled out of the driver here by name.
"""

import ast
import os
import re
import subprocess
from types import SimpleNamespace

import pytest

_CONTAINER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_MODELS_DIR = os.path.join(_CONTAINER_DIR, "models")

COMMIT = "f91db411c50efee93d8db7aeb323885650f6f722"  # pragma: allowlist secret - public upstream git commit id, not a secret


def _read(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def _driver_function(name, subprocess_module):
    """The driver's ``name``, compiled on its own with ``os`` and the given ``subprocess``."""
    source = _read(os.path.join(_MODELS_DIR, "sam3d.py"))
    driver = source.split("DRIVER_TEMPLATE = '''", 1)[1].split("'''", 1)[0]
    functions = [node for node in ast.parse(driver).body
                 if isinstance(node, ast.FunctionDef) and node.name == name]
    assert len(functions) == 1, "the driver defines it exactly once"
    namespace = {"os": os, "subprocess": subprocess_module}
    exec(compile(ast.Module(body=functions, type_ignores=[]), "<sam3d driver>", "exec"),  # nosec B102
         namespace)
    return namespace[name]


class _FakeSubprocess:
    """Records git calls and answers them the way git does on the root-owned clone."""

    def __init__(self, returncode=128, stdout="",
                 stderr="fatal: detected dubious ownership in repository at '/opt/sam3d'\n"):
        self.calls = []
        self._result = SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)

    def run(self, args, **kwargs):
        self.calls.append(args)
        return self._result


def test_reads_the_commit_file_and_does_not_call_git(tmp_path):
    (tmp_path / "VAMS_UPSTREAM_COMMIT").write_text(COMMIT + "\n", encoding="utf-8")
    fake = _FakeSubprocess()
    upstream_commit = _driver_function("upstream_commit", fake)

    assert upstream_commit(str(tmp_path)) == COMMIT
    assert fake.calls == []


@pytest.mark.parametrize("content", [None, "", "  \n"], ids=["missing", "empty", "blank"])
def test_falls_back_to_git_without_a_commit_file(tmp_path, content):
    if content is not None:
        (tmp_path / "VAMS_UPSTREAM_COMMIT").write_text(content, encoding="utf-8")
    fake = _FakeSubprocess(returncode=0, stdout=COMMIT + "\n", stderr="")
    upstream_commit = _driver_function("upstream_commit", fake)

    assert upstream_commit(str(tmp_path)) == COMMIT
    assert fake.calls == [["git", "-C", str(tmp_path), "rev-parse", "HEAD"]]


def test_reports_git_refusal_when_there_is_no_commit_file(tmp_path):
    upstream_commit = _driver_function("upstream_commit", _FakeSubprocess())

    assert upstream_commit(str(tmp_path)).startswith("unreadable: fatal: detected dubious ownership")


def test_reports_a_git_that_cannot_start(tmp_path):
    class _Missing:
        @staticmethod
        def run(args, **kwargs):
            raise FileNotFoundError("git")

    upstream_commit = _driver_function("upstream_commit", _Missing)

    assert upstream_commit(str(tmp_path)).startswith("unreadable: FileNotFoundError")


def test_the_image_writes_the_commit_file_into_the_checkout_the_driver_reads():
    """The file the driver reads is the one the build writes, at the checkout the adapter passes."""
    adapter = _read(os.path.join(_MODELS_DIR, "sam3d.py"))
    repo_dir = re.search(r'^\s+REPO_DIR = "([^"]+)"', adapter, re.MULTILINE).group(1)
    dockerfile = _read(os.path.join(_CONTAINER_DIR, "Dockerfile.sam3d"))

    assert "git rev-parse HEAD > " + repo_dir + "/VAMS_UPSTREAM_COMMIT" in dockerfile
    assert '"upstreamCommit": upstream_commit(settings["repo_dir"])' in adapter
    assert '"repo_dir": self.REPO_DIR' in adapter


def test_git_on_a_real_checkout_still_works_as_the_fallback(tmp_path):
    """Without a commit file the driver still reads an ordinary checkout through git."""
    git = subprocess.run(["git", "--version"], capture_output=True, text=True)
    if git.returncode != 0:
        pytest.skip("git is not available")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "-c", "user.email=t@example.com", "-c", "user.name=t",
                    "commit", "-q", "--allow-empty", "-m", "x"], check=True)
    head = subprocess.run(["git", "-C", str(tmp_path), "rev-parse", "HEAD"],
                          capture_output=True, text=True, check=True).stdout.strip()

    assert _driver_function("upstream_commit", subprocess)(str(tmp_path)) == head
