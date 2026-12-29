#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The FoundationFlow image: digest-pinned bases, a pinned clone, hashed locks, the kernel built for the
supported GPUs in the builder stage only, and a non-root runtime that can read its code."""

import json
import os
import re

import pytest

pytestmark = pytest.mark.unit

CONTAINER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCKERFILE = open(os.path.join(CONTAINER, "Dockerfile"), encoding="utf-8").read()
LINES = [line.strip() for line in DOCKERFILE.splitlines()]


def stages():
    parts = re.split(r"^FROM ", DOCKERFILE, flags=re.M)[1:]
    return [("FROM " + part) for part in parts]


def test_two_stages_on_digest_pinned_cuda_images_of_one_release():
    froms = [line for line in LINES if line.startswith("FROM ")]
    assert len(froms) == 2
    assert all(re.search(r"@sha256:[0-9a-f]{64}", line) for line in froms)
    assert "12.8.1-devel-ubuntu24.04@" in froms[0] and froms[0].endswith("AS builder")
    assert "12.8.1-base-ubuntu24.04@" in froms[1]


def test_the_clone_is_pinned_and_recorded_in_one_instruction():
    commit = re.search(r"ARG FOUNDATIONFLOW_COMMIT=([0-9a-f]{40})$", DOCKERFILE, re.M).group(1)
    assert 'test "$(git rev-parse HEAD)" = "${FOUNDATIONFLOW_COMMIT}"' in DOCKERFILE
    assert "VAMS_UPSTREAM_COMMIT" in DOCKERFILE
    out_of_lock = json.load(open(os.path.join(CONTAINER, "out-of-lock.json")))
    assert {p["commit"] for p in out_of_lock["packages"]} == {commit}


def test_python_packages_come_from_the_hashed_exports_wheels_only():
    installs = [line for line in DOCKERFILE.replace("\\\n", " ").splitlines() if "pip install" in line]
    locked = [line for line in installs if "-r /opt/locks/" in line]
    assert len(locked) == 2
    assert all("--require-hashes" in line and "--only-binary :all:" in line for line in locked)


def test_the_kernel_is_built_for_ampere_ada_and_hopper_and_checked():
    assert 'ENV TORCH_CUDA_ARCH_LIST="8.0;8.6;8.9;9.0+PTX"' in DOCKERFILE
    for arch in ("sm_80", "sm_86", "sm_89", "sm_90"):
        assert arch in DOCKERFILE
    builder, runtime = stages()
    assert "build-essential" in builder and "build-essential" not in runtime
    assert "correlation_cuda" in builder and "pip install" not in runtime


def test_the_runtime_is_non_root_and_its_code_is_readable():
    runtime = stages()[1].splitlines()
    copy_at = [i for i, line in enumerate(runtime) if line.startswith("COPY __main__.py")]
    assert len(copy_at) == 1
    assert runtime[copy_at[0] + 1].startswith("RUN chmod -R a+rX /opt/ml/code")
    users = [line for line in runtime if line.startswith("USER ")]
    assert users == ["USER 10000:10000"]
    assert max(i for i, line in enumerate(runtime) if line.startswith("COPY")) < runtime.index("USER 10000:10000")


def test_every_container_module_is_copied():
    copied = re.search(r"^COPY (__main__\.py[^\n]*) /opt/ml/code/$", DOCKERFILE, re.M).group(1).split()
    modules = sorted(name for name in os.listdir(CONTAINER) if name.endswith(".py") or name == "entrypoint.sh")
    assert sorted(copied) == modules
