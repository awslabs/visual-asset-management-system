# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Each Image to 3D image's hashed exports install together, so the image's ``pip check`` passes (#2108).

``uv lock`` applies ``override-dependencies`` while locking, so a lock can hold a version a locked package's own
metadata forbids (Pillow 13 beside a gradio that requires pillow<11). The image build then fails at ``pip check``
in CodeBuild, long after CI. ``locks/tools/check_resolvable.py`` resolves the three exports of each image with the
packages' real metadata; these tests run it on every image and check how it builds its command.

The resolution needs uv and network access, so its test carries the ``network`` marker. The pipeline test runner
(``backendPipelines/ci/pipeline_tests.py``) builds every suite with uv and names it in ``VAMS_PIPELINE_TESTS_UV``;
in CI, where the workflow installs that uv, a missing one fails. Elsewhere a machine without uv skips the resolution
with that reason. An index that cannot be reached is retried once and then skips the image with uv's message, so a
registry outage does not fail unrelated changes: only a conflict ("No solution found") or another uv error fails.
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
RUNNER_UV = os.environ.get("VAMS_PIPELINE_TESTS_UV")

# uv 0.13.8's messages (the version the pyproject files require), as it prints them.
UV_CONFLICT = (
    "error: No solution found when resolving dependencies\n"
    "  cause: Because gradio==4.8.0 depends on pillow>=8.0,<11.0 and you require gradio==4.8.0, we can conclude"
    " that your requirements and pillow==13.0.0 are incompatible."
)
UV_UNREACHABLE = (
    "error: Request failed after 3 retries in 11.2s\n"
    "  cause: Failed to fetch: https://pypi.org/simple/torch/\n"
    "  cause: error sending request for url (https://pypi.org/simple/torch/)\n"
    "  cause: client error (Connect)\n"
    "  cause: dns error\n"
    "  cause: failed to lookup address information: Name or service not known"
)
UV_SERVER_ERROR = (
    "error: Request failed after 3 retries in 6.3s\n"
    "  cause: Failed to fetch: https://download.pytorch.org/whl/cu128/torch/\n"
    "  cause: HTTP status server error (503 Service Unavailable) for url"
    " (https://download.pytorch.org/whl/cu128/torch/)"
)
UV_MISSING_WHEEL = (
    "error: Failed to download `flash-attn @ https://example.invalid/flash_attn-2.7.4-cp312-linux_x86_64.whl`\n"
    "  cause: Failed to fetch: https://example.invalid/flash_attn-2.7.4-cp312-linux_x86_64.whl\n"
    "  cause: HTTP status client error (404 Not Found) for url"
    " (https://example.invalid/flash_attn-2.7.4-cp312-linux_x86_64.whl)"
)


def _uv():
    """The uv to resolve with, or a skip (or, where the CI workflow installed uv, a failure) without one."""
    if RUNNER_UV:
        if shutil.which(RUNNER_UV) is None:
            message = f"the pipeline test runner built this suite with {RUNNER_UV}, which is no longer there"
            if IN_CI:
                pytest.fail(message)
            pytest.skip(message)
        return RUNNER_UV
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is not on PATH")
    return uv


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
@pytest.mark.parametrize("returncode, message, expected", [
    (0, "", "ok"),
    (1, UV_CONFLICT, "conflict"),
    (1, UV_UNREACHABLE, "network"),
    (2, UV_SERVER_ERROR, "network"),
    (1, UV_MISSING_WHEEL, "error"),
    (2, "error: unexpected argument '--bogus' found", "error"),
    (1, UV_UNREACHABLE + "\n" + UV_CONFLICT, "conflict"),
], ids=["ok", "conflict", "unreachable", "server-error", "missing-wheel", "bad-argument", "conflict-wins"])
def test_a_uv_failure_is_told_apart(returncode, message, expected):
    assert resolvable.classify(returncode, message) == expected


class _Result:
    def __init__(self, returncode, stderr):
        self.returncode, self.stderr, self.stdout = returncode, stderr, ""


def _runs(*results):
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        return results[len(calls) - 1]

    return run, calls


@pytest.mark.unit
def test_an_unreachable_index_is_tried_twice_then_reported():
    run, calls = _runs(_Result(1, UV_UNREACHABLE), _Result(1, UV_UNREACHABLE))
    assert resolvable.resolve(IMAGES[0], "uv", run=run) == ("network", UV_UNREACHABLE.strip())
    assert len(calls) == 2


@pytest.mark.unit
def test_a_second_try_that_resolves_passes():
    run, calls = _runs(_Result(1, UV_UNREACHABLE), _Result(0, ""))
    assert resolvable.resolve(IMAGES[0], "uv", run=run) == ("ok", "")
    assert len(calls) == 2


@pytest.mark.unit
def test_a_conflict_is_not_retried():
    run, calls = _runs(_Result(1, UV_CONFLICT))
    assert resolvable.resolve(IMAGES[0], "uv", run=run) == ("conflict", UV_CONFLICT.strip())
    assert len(calls) == 1


@pytest.mark.network
@pytest.mark.parametrize("image_dir", IMAGES, ids=[os.path.basename(p) for p in IMAGES])
def test_the_image_exports_resolve_together(image_dir):
    status, message = resolvable.resolve(image_dir, _uv())
    name = os.path.basename(image_dir)
    if status == "network":
        pytest.skip(f"{name}: PyPI or the PyTorch index could not be reached twice, so the resolution was not "
                    f"checked: {message.splitlines()[-1] if message else 'no message'}")
    assert status == "ok", f"{name}: the exports cannot be installed together ({status}):\n{message}"
