# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Each Image to 3D image's hashed exports install together, so the image's ``pip check`` passes (#2108).

``uv lock`` applies ``override-dependencies`` while locking, so a lock can hold a version a locked package's own
metadata forbids (Pillow 13 beside a gradio that requires pillow<11). The image build then fails at ``pip check``
in CodeBuild, long after CI. ``locks/tools/check_resolvable.py`` resolves the three exports of each image with the
packages' real metadata; these tests run it on every image and check how it builds its command.

The resolution needs uv and network access. CI provides both (the pipeline test runner builds every suite with uv),
so there a missing uv fails; on a machine without uv the resolution tests are skipped with that reason.
"""

import importlib.util
import os
import shutil

import pytest

TOOLS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "locks", "tools")
_spec = importlib.util.spec_from_file_location("check_resolvable", os.path.join(TOOLS_DIR, "check_resolvable.py"))
resolvable = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(resolvable)

IMAGES = resolvable.image_dirs()
IN_CI = os.environ.get("CI", "").lower() == "true"


@pytest.mark.unit
def test_every_image_lock_is_checked():
    names = sorted(os.path.basename(path) for path in IMAGES)
    assert names == ["blenderagent", "hunyuan3d", "sam3d", "stable3dgen", "step1x3d", "trellis2", "triposr"]


@pytest.mark.unit
@pytest.mark.parametrize("image_dir", IMAGES, ids=[os.path.basename(p) for p in IMAGES])
def test_the_command_uses_the_image_python_platform_index_and_all_three_exports(image_dir):
    cmd = resolvable.compile_command(image_dir, uv="uv")
    text = open(os.path.join(image_dir, "pyproject.toml"), encoding="utf-8").read()
    assert cmd[:3] == ["uv", "pip", "compile"]
    assert cmd[cmd.index("--python-version") + 1] == resolvable.python_version(text)
    assert cmd[cmd.index("--python-platform") + 1] == "x86_64-manylinux_2_35"
    for url in resolvable.index_urls(text):
        assert url in cmd
    assert resolvable.index_urls(text), "every image takes torch from its PyTorch index"
    for name in resolvable.EXPORTS:
        assert os.path.join(image_dir, name) in cmd


@pytest.mark.unit
@pytest.mark.parametrize("text, expected", [
    ('requires-python = ">=3.12,<3.13"', "3.12"),
    ('requires-python = ">=3.11,<3.11.5"', "3.11"),
    ('requires-python = ">=3.10,<3.11"', "3.10"),
])
def test_python_version_is_the_lower_bound(text, expected):
    assert resolvable.python_version(text) == expected


@pytest.mark.unit
@pytest.mark.parametrize("image_dir", IMAGES, ids=[os.path.basename(p) for p in IMAGES])
def test_the_image_exports_resolve_together(image_dir):
    uv = shutil.which("uv")
    if uv is None:
        if IN_CI:
            pytest.fail("uv is not on PATH; the pipeline test job installs it")
        pytest.skip("uv is not on PATH")
    ok, message = resolvable.check(image_dir, uv)
    assert ok, f"{os.path.basename(image_dir)}: the exports cannot be installed together:\n{message}"
