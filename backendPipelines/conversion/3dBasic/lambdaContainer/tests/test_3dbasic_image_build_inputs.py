#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""What goes into the 3D Basic Conversion image (#506, #510).

- ``requirements.txt`` is the hashed export of ``uv.lock`` (backend ``CLAUDE.md``, "Updating Python
  Dependencies"; ``pip install --require-hashes``): the Dockerfile installs the requirements file, so a hand edit that disagrees with the
  lock ships one version and is silently reverted by the next export. Both files are compared package
  by package.
- Pillow is installed. trimesh decodes and encodes texture images through it; without it textures are
  dropped from every conversion and an OBJ with texture coordinates fails to load (#506).
- The base image is pinned by digest, so two builds of one commit start from the same image.
- ``.dockerignore`` keeps the tests, the uv project files and local caches out of ``COPY . .`` while every
  runtime module still enters the image.
"""

import fnmatch
import os
import re
import tomllib

import pytest

_LAMBDA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# The modules lambda.py imports from the build context. A runtime module the ignore file excluded would
# fail at container RUNTIME, not at the image build.
_RUNTIME_PATHS = ("lambda.py", "conversion_service.py", "batch_entry.py", "referenced_files.py", "size_check.py", "conversion_worker.py", "scene_limits.py", "archive_guard.py", "xml_guard.py", "units_axes.py", "usd_io.py", "model_formats.py", "expansion_bounds.py", "reference_collectors.py", "incomplete_result.py", "placed_references.py", "step_limits.py", "fbx_scene.py", "vertex_normals.py", "common/logger.py", "requirements.txt", "requirements-step.txt")


def _read(name):
    with open(os.path.join(_LAMBDA_DIR, name), encoding="utf-8") as handle:
        return handle.read()


def _requirements():
    pins = {}
    for line in _read("requirements.txt").splitlines():
        match = re.match(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;]+)", line)
        if match:
            pins[match.group(1).lower().replace("_", "-")] = match.group(2)
    return pins


def _lock():
    """Name -> version of the packages the default image installs: the project's runtime dependencies and
    everything they pull in. The optional ``step`` group (cascadio) is exported to requirements-step.txt."""
    with open(os.path.join(_LAMBDA_DIR, "uv.lock"), "rb") as handle:
        packages = {p["name"]: p for p in tomllib.load(handle)["package"]}
    with open(os.path.join(_LAMBDA_DIR, "pyproject.toml"), "rb") as handle:
        project = tomllib.load(handle)["project"]["name"]
    seen, todo = set(), [project]
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        todo.extend(dep["name"] for dep in packages[name].get("dependencies", []))
    return {name: packages[name]["version"] for name in seen if name != project}


def _dockerignore_patterns():
    patterns = []
    for line in _read(".dockerignore").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            patterns.append(line)
    return patterns


def _ignored(path, patterns):
    """Whether a build-context path is excluded: a pattern matches the path or one of its parents.
    Enough of Docker's matching for the plain patterns this file uses (no `!` exceptions)."""
    parts = path.split("/")
    candidates = ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]
    for pattern in patterns:
        assert not pattern.startswith("!"), "exceptions are not modelled by this check"
        bare = pattern.rstrip("/")
        for candidate in candidates:
            if fnmatch.fnmatch(candidate, bare) or (
                    bare.startswith("**/") and fnmatch.fnmatch(candidate.split("/")[-1], bare[3:])):
                return True
    return False


@pytest.mark.unit
class TestRequirementsAreTheLockExport:
    def test_the_two_files_pin_the_same_packages_at_the_same_versions(self):
        assert _requirements() == _lock()

    def test_the_comparison_is_not_vacuous(self):
        # Control: both readers found the packages, so equality above is not two empty dicts.
        assert {"trimesh", "numpy", "pillow", "aws-lambda-powertools"} <= set(_requirements())

    def test_pillow_is_installed(self):
        assert "pillow" in _requirements()
        assert re.search(r"(?m)^\s*\"pillow[>=<]", _read("pyproject.toml"))

    def test_trimesh_is_on_the_5x_line(self):
        assert int(_requirements()["trimesh"].split(".")[0]) >= 5

    def test_every_requirement_carries_hashes_and_the_install_requires_them(self):
        # `pip install --require-hashes` refuses a package without a hash and any file whose hash is
        # not listed, so the image holds exactly the locked packages.
        blocks = re.split(r"(?m)^(?=[A-Za-z0-9])", _read("requirements.txt"))
        entries = [block for block in blocks if block.strip() and not block.lstrip().startswith("#")]
        assert entries
        for entry in entries:
            assert re.search(r"--hash=sha256:[0-9a-f]{64}", entry), entry.splitlines()[0]
        install = [line for line in _read("Dockerfile").splitlines()
                   if line.startswith("RUN pip install") and "requirements.txt" in line]
        assert len(install) == 1 and all(flag in install[0] for flag in ("--require-hashes", "--no-deps", "--only-binary=:all:")), install

    def test_the_pyproject_floor_matches_the_lock(self):
        # The direct dependencies' floors are the locked releases, so a re-lock cannot drift below.
        with open(os.path.join(_LAMBDA_DIR, "pyproject.toml"), "rb") as handle:
            declared = tomllib.load(handle)["project"]["dependencies"]
        floors = {}
        for requirement in declared:
            match = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)>=([0-9][^,\s]*)", requirement)
            if match:
                floors[match.group(1).lower()] = match.group(2)
        pins = _requirements()
        for name in ("trimesh", "aws-lambda-powertools", "pillow"):
            assert floors[name] == pins[name], name


@pytest.mark.unit
class TestBaseImage:
    def test_the_base_image_is_pinned_by_digest_for_amd64(self):
        # Four stages from one pinned Amazon Linux digest: the Assimp builder, the shared function image
        # (`base-with-code`) and its two final targets, so the binary the builder compiles links against
        # the libraries both tiers run with. The Lambda target is last: a build without --target is
        # the image the function has always run. The `batch-cad` stage (native CAD, issue 2852) sits
        # between them on a Debian base of its own and shares nothing with the four; its pin is held by
        # test_3dbasic_native_cad_image.py.
        froms = [line for line in _read("Dockerfile").splitlines() if line.startswith("FROM")]
        assert len(froms) == 5, froms
        digest = r"public\.ecr\.aws/lambda/python:3\.12@sha256:[0-9a-f]{64}"
        assert re.match(rf"^FROM --platform=linux/amd64 {digest} AS assimp-builder$", froms[0]), froms[0]
        assert re.match(rf"^FROM --platform=linux/amd64 {digest} AS base-with-code$", froms[1]), froms[1]
        assert froms[0].split()[2] == froms[1].split()[2]
        assert froms[2] == "FROM base-with-code AS batch", froms[2]
        assert froms[3].endswith(" AS batch-cad") and "lambda/python" not in froms[3], froms[3]
        assert froms[4] == "FROM base-with-code AS lambda", froms[4]

    def test_the_assimp_source_is_a_tag_clone_checked_against_a_pinned_commit(self):
        # GitHub generates a tag's source archive, so its bytes can change; the commit cannot. The
        # build clones the tag (from ASSIMP_REPO, which a mirror can override) and fails unless the
        # clone is the pinned commit, before anything is configured or compiled.
        dockerfile = _read("Dockerfile")
        assert re.search(r"(?m)^ARG ASSIMP_VERSION=6\.0\.6$", dockerfile)
        assert re.search(r"(?m)^ARG ASSIMP_TAG=v6\.0\.6$", dockerfile)
        assert re.search(r"(?m)^ARG ASSIMP_COMMIT=[0-9a-f]{40}$", dockerfile)
        assert re.search(r"(?m)^ARG ASSIMP_REPO=https://github\.com/assimp/assimp\.git$", dockerfile)
        assert "tar.gz" not in dockerfile and "ASSIMP_SHA256" not in dockerfile
        build = dockerfile[dockerfile.index('git -c advice.detachedHead=false clone'):]
        check = 'test "$(git -C /tmp/assimp rev-parse HEAD)" = "${ASSIMP_COMMIT}"'
        assert check in build
        assert build.index(check) < build.index("cmake -S")
        assert '--depth 1 --branch "${ASSIMP_TAG}" "${ASSIMP_REPO}"' in build

    def test_the_step_packages_install_only_when_the_build_argument_is_true(self):
        dockerfile = _read("Dockerfile")
        assert re.search(r"(?m)^ARG ENABLE_STEP_INPUT=false$", dockerfile)
        step = [line for line in dockerfile.splitlines() if "requirements-step.txt" in line and "pip install" in line]
        assert len(step) == 1 and "--require-hashes" in step[0] and "--only-binary=:all:" in step[0], step
        assert 'if [ "${ENABLE_STEP_INPUT}" = "true" ]' in dockerfile
        assert "cascadio" not in _read("requirements.txt")
        assert "cascadio==" in _read("requirements-step.txt")


@pytest.mark.unit
class TestDockerIgnore:
    @pytest.mark.parametrize("path", [
        "tests/test_conversion_contract.py", "tests/conftest.py", "__pycache__/lambda.cpython-312.pyc",
        "common/__pycache__/logger.cpython-312.pyc", ".pytest_cache/v/cache/nodeids", "uv.lock",
        "pyproject.toml", "Dockerfile", ".dockerignore",
    ])
    def test_it_keeps_build_only_files_out_of_the_image(self, path):
        assert _ignored(path, _dockerignore_patterns()), path

    @pytest.mark.parametrize("path", _RUNTIME_PATHS)
    def test_it_lets_every_runtime_file_in(self, path):
        assert os.path.isfile(os.path.join(_LAMBDA_DIR, path)), path
        assert not _ignored(path, _dockerignore_patterns()), path

    def test_every_local_module_lambda_imports_is_a_runtime_path(self):
        # A new module beside lambda.py has to be listed above, which is what makes the check above
        # cover it.
        local = {name[:-3] for name in os.listdir(_LAMBDA_DIR) if name.endswith(".py")}
        imported = set(re.findall(r"(?m)^(?:import|from)\s+([A-Za-z_][A-Za-z0-9_]*)", _read("lambda.py")))
        for module in sorted(imported & (local | {"common"})):
            assert any(p == f"{module}.py" or p.startswith(f"{module}/") for p in _RUNTIME_PATHS), module
