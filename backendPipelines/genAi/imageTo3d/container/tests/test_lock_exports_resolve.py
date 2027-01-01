# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Each Image to 3D image's hashed exports install together, so the image's ``pip check`` passes (#2108).

``uv lock`` applies ``override-dependencies`` while locking, so a lock can hold a version a locked package's own
metadata forbids (Pillow 13 beside a gradio that requires pillow<11). The image build then fails at ``pip check``
in CodeBuild, long after CI. ``locks/tools/check_resolvable.py`` resolves the three exports of each image with the
packages' real metadata; these tests run it on every image and check how it builds its command. The resolution is a
hash-checked dry-run install, so a source distribution it builds, and the build backend it builds it with, must
match the lock's hashes; the ``network`` tests below show a wrong hash in either place failing.

The resolution needs uv and network access, so its test carries the ``network`` marker. The pipeline test runner
(``backendPipelines/ci/pipeline_tests.py``) builds every suite with uv and names it in ``VAMS_PIPELINE_TESTS_UV``;
in CI, where the workflow installs that uv, a missing one fails. Elsewhere a machine without uv skips the resolution
with that reason. An index that cannot be reached is retried once and then skips the image with uv's message, so a
registry outage does not fail unrelated changes: only a conflict ("No solution found") or another uv error fails.
"""

import importlib.util
import os
import shutil
import textwrap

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
UV_HASH_MISMATCH = (
    "error: Failed to download and build `antlr4-python3-runtime==4.9.3`\n"
    "  cause: Failed to install requirements from `build-system.requires`\n"
    "  cause: Failed to download `setuptools==78.1.0`\n"
    "  cause: Hash mismatch for `setuptools==78.1.0`\n\n"
    "         Expected:\n"
    "           sha256:0000000000000000000000000000000000000000000000000000000000000000"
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
    cmd = resolvable.resolve_command(image_dir, "/scratch/target", uv="uv")
    text = open(os.path.join(image_dir, "pyproject.toml"), encoding="utf-8").read()
    assert cmd[:3] == ["uv", "pip", "install"]
    assert cmd[cmd.index("--python-version") + 1] == resolvable.python_version(text)
    assert cmd[cmd.index("--python-platform") + 1] == "x86_64-manylinux_2_35"
    for url in resolvable.index_urls(text):
        assert url in cmd
    assert resolvable.index_urls(text), "every image takes torch from its PyTorch index"
    pairs = list(zip(cmd, cmd[1:]))
    for name in resolvable.EXPORTS:
        assert ("-r", os.path.join(image_dir, name)) in pairs


@pytest.mark.unit
@pytest.mark.parametrize("image_dir", IMAGES, ids=[os.path.basename(p) for p in IMAGES])
def test_the_command_checks_hashes_and_installs_nothing(image_dir):
    # uv pip compile ignores --hash pins; a hash-checked dry-run install into an empty scratch target checks them and
    # writes nothing, and the hashed build lock constrains the backends a source distribution is built with.
    cmd = resolvable.resolve_command(image_dir, "/scratch/target", uv="uv")
    assert "compile" not in cmd
    assert "--dry-run" in cmd and "--require-hashes" in cmd
    assert cmd[cmd.index("--target") + 1] == "/scratch/target"
    assert cmd[cmd.index("--build-constraints") + 1] == os.path.join(image_dir, "requirements-build.lock")


@pytest.mark.unit
def test_an_image_dependency_metadata_reaches_the_resolution():
    # step1x3d declares the dependency lists its lock was resolved with (open3d, deepspeed); without them the dry-run
    # reads deepspeed's build-time list, which names nvidia-ml-py, a package the lock does not hold.
    step1x3d = next(path for path in IMAGES if os.path.basename(path) == "step1x3d")
    text = open(os.path.join(step1x3d, "pyproject.toml"), encoding="utf-8").read()
    config = resolvable.dependency_metadata(text)
    assert config.count("[[dependency-metadata]]") == 2
    assert 'name = "deepspeed"' in config and 'name = "open3d"' in config
    assert "tool.uv" not in config
    cmd = resolvable.resolve_command(step1x3d, "/scratch/target", uv="uv", config_file="/scratch/uv.toml")
    assert cmd[cmd.index("--config-file") + 1] == "/scratch/uv.toml"
    triposr = next(path for path in IMAGES if os.path.basename(path) == "triposr")
    assert resolvable.dependency_metadata(open(os.path.join(triposr, "pyproject.toml"), encoding="utf-8").read()) == ""
    assert "--config-file" not in resolvable.resolve_command(triposr, "/scratch/target", uv="uv")


@pytest.mark.unit
def test_an_allowed_unmet_override_is_passed_with_its_hashes():
    # sam3d holds Pillow 13 over gradio's pillow<12 (Dockerfile.sam3d allows that one pip check line); the dry-run
    # needs the override, with the lock's hashes because --require-hashes wants one on every requirement.
    sam3d = next(path for path in IMAGES if os.path.basename(path) == "sam3d")
    text = resolvable.override_text(sam3d, resolvable.ALLOWED_UNMET_OVERRIDES["sam3d"])
    assert text.startswith("pillow==13.0.0 ") and "--hash=sha256:" in text and "gradio" not in text
    cmd = resolvable.resolve_command(sam3d, "/scratch/target", uv="uv", override_file="/scratch/overrides.txt")
    assert cmd[cmd.index("--override") + 1] == "/scratch/overrides.txt"
    triposr = next(path for path in IMAGES if os.path.basename(path) == "triposr")
    assert "--override" not in resolvable.resolve_command(triposr, "/scratch/target", uv="uv")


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
    (1, UV_HASH_MISMATCH, "hash"),
    (1, UV_MISSING_WHEEL, "error"),
    (2, "error: unexpected argument '--bogus' found", "error"),
    (1, UV_UNREACHABLE + "\n" + UV_CONFLICT, "conflict"),
], ids=["ok", "conflict", "unreachable", "server-error", "hash-mismatch", "missing-wheel", "bad-argument",
        "conflict-wins"])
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
def test_the_scratch_target_and_config_are_removed():
    seen = []

    def run(cmd, **kwargs):
        target = cmd[cmd.index("--target") + 1]
        seen.append(os.path.dirname(target))
        assert os.path.isdir(os.path.dirname(target))
        return _Result(0, "")

    step1x3d = next(path for path in IMAGES if os.path.basename(path) == "step1x3d")
    assert resolvable.resolve(step1x3d, "uv", run=run) == ("ok", "")
    assert seen and not os.path.exists(seen[0])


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


# antlr4-python3-runtime 4.9.3 is published only as a source distribution, so resolving it builds it with setuptools.
ANTLR4 = "antlr4-python3-runtime==4.9.3"
ANTLR4_SHA256 = "f224469b4168294902bb1efa80a8bf7855f24c99aef99cbefc1bcd3cce77881b"  # pragma: allowlist secret - test fixture, a hash or id, not a secret
SETUPTOOLS = "setuptools==78.1.0"
SETUPTOOLS_SHA256 = "3e386e96793c8702ae83d17b853fb93d3e09ef82ec62722e61da5cd22376dcd8"  # pragma: allowlist secret - test fixture, a hash or id, not a secret
WRONG = "0" * 64


def _image(tmp_path, antlr4_hash, setuptools_hash):
    """A one-package image directory: the sdist in requirements.lock, its build backend in requirements-build.lock."""
    tmp_path = tmp_path / "image"
    tmp_path.mkdir()
    (tmp_path / "pyproject.toml").write_text(textwrap.dedent("""\
        [project]
        name = "resolution-check"
        version = "0"
        requires-python = ">=3.12,<3.13"
        """))
    (tmp_path / "requirements.lock").write_text(f"{ANTLR4} --hash=sha256:{antlr4_hash}\n")
    (tmp_path / "requirements-build.lock").write_text(f"{SETUPTOOLS} --hash=sha256:{setuptools_hash}\n")
    return str(tmp_path)


@pytest.mark.network
@pytest.mark.parametrize("antlr4_hash, setuptools_hash, expected, named", [
    (ANTLR4_SHA256, SETUPTOOLS_SHA256, "ok", None),
    (WRONG, SETUPTOOLS_SHA256, "hash", ANTLR4),
    (ANTLR4_SHA256, WRONG, "hash", SETUPTOOLS),
], ids=["matching-hashes", "wrong-sdist-hash", "wrong-build-backend-hash"])
def test_a_wrong_hash_fails_before_anything_is_built(tmp_path, monkeypatch, antlr4_hash, setuptools_hash, expected,
                                                    named):
    # A cache of its own, so the source distribution is downloaded and built here rather than read from a cache an
    # earlier case filled (a cached build installs no build backend, so its hash would not be read).
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "uv-cache"))
    status, message = resolvable.resolve(_image(tmp_path, antlr4_hash, setuptools_hash), _uv())
    if status == "network":
        pytest.skip(f"PyPI could not be reached twice: {message.splitlines()[-1] if message else 'no message'}")
    assert status == expected, message
    if named:
        assert f"Hash mismatch for `{named}`" in message
