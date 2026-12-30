# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The SAM 3D hydra patch has to be wired into the build, offline, and has to fail loudly."""

import hashlib
import importlib.metadata
import os
import subprocess
import sys

import pytest

CONTAINER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PATCH = os.path.join(CONTAINER_DIR, "patches", "sam3d_hydra_job_exception.py")
ORIGINAL_SHA256 = "bdeb45521f6301af997f1f977ad8a808a7120dfee3938989915498f2c8cc38d8"
PATCHED_SHA256 = "b5799ea99626593e7650cd6ab7e15639e32d495d1a16f71d627811f86a2a6fba"


def _run(path):
    return subprocess.run([sys.executable, PATCH, path], capture_output=True, text=True)


def test_the_build_copies_and_runs_the_patch_and_downloads_nothing():
    with open(os.path.join(CONTAINER_DIR, "Dockerfile.sam3d"), encoding="utf-8") as fh:
        lines = [ln for ln in fh.read().splitlines() if not ln.lstrip().startswith("#")]
    dockerfile = "\n".join(lines)
    assert "COPY patches/sam3d_hydra_job_exception.py" in dockerfile
    assert "python /opt/ml/code/patches/sam3d_hydra_job_exception.py" in dockerfile
    assert "patching/hydra" not in dockerfile, "the download-based upstream script is still run"


def test_it_refuses_a_file_that_is_not_the_expected_hydra_file(tmp_path):
    target = tmp_path / "utils.py"
    target.write_text("import sys\n", encoding="utf-8")
    result = _run(str(target))
    assert result.returncode != 0
    assert "re-derive" in result.stderr
    assert target.read_text(encoding="utf-8") == "import sys\n"


def _installed_hydra_file():
    try:
        if importlib.metadata.version("hydra-core") != "1.3.2":
            return None
        import hydra.core.utils as utils
    except Exception:
        return None
    return utils.__file__


@pytest.mark.skipif(_installed_hydra_file() is None, reason="hydra-core 1.3.2 is not installed")
def test_it_patches_hydra_1_3_2_to_the_expected_hash_and_is_idempotent(tmp_path):
    with open(_installed_hydra_file(), "rb") as fh:
        raw = fh.read()
    if hashlib.sha256(raw).hexdigest() == PATCHED_SHA256:
        pytest.skip("the installed hydra is already patched")
    assert hashlib.sha256(raw).hexdigest() == ORIGINAL_SHA256
    target = tmp_path / "utils.py"
    target.write_bytes(raw)
    assert _run(str(target)).returncode == 0
    assert hashlib.sha256(target.read_bytes()).hexdigest() == PATCHED_SHA256
    assert _run(str(target)).returncode == 0
