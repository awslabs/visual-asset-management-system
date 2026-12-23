#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The `batch-cad` Dockerfile target of the 3D Basic Conversion image (issue 2852).

The target holds NVIDIA's `usd-convert-cad` converter, whose wheel needs glibc 2.35 or newer, so it is a
separate stage on a Debian base and the Amazon Linux stages stay as they were. Read from the Dockerfile
itself, instruction by instruction with continuation lines joined, and split into stages at each FROM:

- the base is Debian 12 with Python 3.12, pinned by digest, and the package layer upgrades before it
  does anything else (the Debian security-update rule of ``backendPipelines/CLAUDE.md``);
- the wheel is installed by SHA-256 into its own virtual environment, with every pip flag that makes the
  hash binding;
- the license, the third-party notices and the per-package licenses are copied into ``/licenses/native-cad/``
  by a layer that fails when any is missing;
- the wheel's bundled, unused copies of the Python runtime are deleted in the install layer, which fails
  the build if they are not where expected or if the converter needs them;
- the stage runs as an unprivileged user, and neither the Lambda nor the standard Batch target depends on it.
"""

import os
import pathlib
import re
import subprocess

import pytest

DOCKERFILE = pathlib.Path(__file__).resolve().parents[1] / "Dockerfile"

PINNED_DEBIAN_BASE = re.compile(
    r"^FROM --platform=linux/amd64 public\.ecr\.aws/docker/library/python:3\.12-slim-bookworm"
    r"@sha256:[0-9a-f]{64} AS batch-cad$"
)
# The converter 0.4.0 linux x86_64 wheel on PyPI (cp312, manylinux_2_35).
WHEEL_SHA256 = "22f84d43545512ee04d32404443043097e614d6bd81ddcdde8681d9b048a40da"


def _instructions():
    joined, current = [], ""
    for raw in DOCKERFILE.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not current and (not line or line.startswith("#")):
            continue
        if current and line.startswith("#"):
            continue
        current = f"{current} {line}" if current else line
        if current.endswith("\\"):
            current = current[:-1].rstrip()
            continue
        joined.append(current)
        current = ""
    return joined


def _stages():
    stages = []
    for instruction in _instructions():
        if instruction.startswith("FROM "):
            stages.append([instruction])
        else:
            assert stages, instruction
            stages[-1].append(instruction)
    return stages


def _cad_stage():
    found = [s for s in _stages() if s[0].endswith(" AS batch-cad")]
    assert len(found) == 1, [s[0] for s in _stages()]
    return found[0]


@pytest.mark.unit
class TestTheBaseImage:
    def test_the_stage_starts_from_a_digest_pinned_debian_12_python_312(self):
        assert PINNED_DEBIAN_BASE.match(_cad_stage()[0]), _cad_stage()[0]

    def test_the_stage_is_not_built_on_the_amazon_linux_base(self):
        assert "lambda/python" not in _cad_stage()[0]

    def test_the_lambda_target_stays_the_last_stage(self):
        assert _stages()[-1][0] == "FROM base-with-code AS lambda"

    def test_neither_older_target_builds_from_the_cad_stage(self):
        for stage in _stages():
            if stage is _cad_stage():
                continue
            assert not any("batch-cad" in i for i in stage[1:]), stage[0]

    def test_the_cad_stage_copies_nothing_from_another_stage(self):
        assert not any(i.startswith("COPY --from=") for i in _cad_stage()), _cad_stage()


@pytest.mark.unit
class TestTheSecurityUpdates:
    def _package_layer(self):
        layers = [i for i in _cad_stage() if i.startswith("RUN ") and "apt-get" in i]
        assert len(layers) == 1, layers
        return layers[0]

    def test_the_package_layer_updates_then_upgrades_in_one_layer(self):
        layer = self._package_layer()
        assert 0 <= layer.find("apt-get update") < layer.find("apt-get upgrade -y"), layer

    def test_the_package_layer_removes_the_lists_in_the_same_layer(self):
        assert self._package_layer().endswith("rm -rf /var/lib/apt/lists/*")

    def test_the_upgrade_comes_before_anything_is_installed_from_the_network(self):
        stage = _cad_stage()
        upgrade = next(n for n, i in enumerate(stage) if "apt-get upgrade -y" in i)
        installs = [n for n, i in enumerate(stage) if "pip install" in i]
        assert installs and upgrade < min(installs)


@pytest.mark.unit
class TestTheConverterWheel:
    def _install_layer(self):
        layers = [i for i in _cad_stage() if i.startswith("RUN ") and "/opt/cad-venv/bin/pip install" in i]
        assert len(layers) == 1, layers
        return layers[0]

    def test_the_hash_and_version_are_pinned_as_build_arguments(self):
        stage = _cad_stage()
        assert "ARG NATIVE_CAD_WHEEL_VERSION=0.4.0" in stage
        assert f"ARG NATIVE_CAD_WHEEL_SHA256={WHEEL_SHA256}" in stage

    def test_the_install_binds_the_hash_and_refuses_sdists_and_dependencies(self):
        layer = self._install_layer()
        for flag in ("--require-hashes", "--only-binary=:all:", "--no-deps"):
            assert flag in layer, flag
        assert "usd-convert-cad==%s --hash=sha256:%s" in layer
        assert '"${NATIVE_CAD_WHEEL_VERSION}" "${NATIVE_CAD_WHEEL_SHA256}"' in layer

    def test_the_converter_has_its_own_virtual_environment(self):
        layer = self._install_layer()
        assert "python -m venv /opt/cad-venv" in layer

    def test_the_converter_is_not_installed_into_the_main_interpreter(self):
        installs = [i for i in _cad_stage() if "usd-convert-cad" in i and "pip install" in i]
        assert all("/opt/cad-venv/bin/pip" in i for i in installs), installs

    def test_the_main_interpreter_installs_only_the_hashed_requirements_export(self):
        # Two installs by hash into the main interpreter: the container's requirements.txt, then the AWS SDK's
        # requirements from native_cad_deps (see TestTheSdkRequirements).
        plain = [i for i in _cad_stage() if i.startswith("RUN python -m pip install")]
        assert len(plain) == 2
        assert all("--require-hashes" in line for line in plain)
        assert "-r requirements.txt" in plain[0] and "-r requirements-native-cad.txt" in plain[1]


@pytest.mark.unit
class TestTheLicenseFiles:
    def _license_layer(self):
        layers = [i for i in _cad_stage() if i.startswith("RUN ") and "/licenses/native-cad" in i]
        assert len(layers) == 1, layers
        return layers[0]

    @pytest.mark.parametrize("name", ["LICENSE.md", "THIRD_PARTY_NOTICES.md"])
    def test_each_file_is_checked_non_empty_before_it_is_copied(self, name):
        layer = self._license_layer()
        check = layer.find(f'test -s "${{SITE}}/usd_convert_cad/{name}"')
        copy = layer.find("cp ")
        assert 0 <= check < copy, layer

    def test_the_package_license_directory_is_checked_and_copied(self):
        layer = self._license_layer()
        assert 'test -d "${SITE}/PACKAGE-LICENSES"' in layer
        assert 'cp -r "${SITE}/PACKAGE-LICENSES" /licenses/native-cad/PACKAGE-LICENSES' in layer

    def test_every_step_is_chained_so_a_missing_file_fails_the_build(self):
        layer = self._license_layer()
        steps = [s.strip() for s in layer[len("RUN "):].split("&&")]
        assert not any(s.endswith("|| true") for s in steps), steps


@pytest.mark.unit
class TestTheRuntimeUser:
    def test_the_stage_drops_to_a_non_root_user(self):
        users = [i for i in _cad_stage() if i.startswith("USER ")]
        assert users, "no USER instruction"
        user = users[-1][len("USER "):].split(":", 1)[0]
        assert user not in ("root", "0"), users

    def test_the_entrypoint_is_the_native_cad_worker(self):
        entry = [i for i in _cad_stage() if i.startswith("ENTRYPOINT ")]
        assert entry == ['ENTRYPOINT ["python", "-u", "native_cad_entry.py"]']

    def test_the_autocad_and_revit_switch_is_not_a_build_argument(self):
        # A build argument would change the CodeBuild image tag; the switch is environment of the job
        # definition (ENABLE_AUTOCAD_REVIT_INPUT, set by CDK).
        assert not [i for i in _cad_stage() if "AUTOCAD_REVIT" in i and i.startswith(("ARG", "ENV"))]


@pytest.mark.unit
class TestTheSdkRequirements:
    """The AWS SDK of the stage is its own project and lock (``native_cad_deps``), exported with hashes, and the
    lock of the Lambda and standard Batch images does not know it."""

    def _group_closure(self):
        import tomllib
        base = DOCKERFILE.parent / "native_cad_deps"
        with open(base / "uv.lock", "rb") as handle:
            packages = {p["name"]: p for p in tomllib.load(handle)["package"]}
        with open(base / "pyproject.toml", "rb") as handle:
            project = tomllib.load(handle)["project"]["name"]
        todo = [d["name"] for d in packages[project]["dependencies"]]
        seen = set()
        while todo:
            name = todo.pop()
            if name in seen:
                continue
            seen.add(name)
            todo.extend(d["name"] for d in packages[name].get("dependencies", []))
        return {name: packages[name]["version"] for name in seen}

    def test_the_file_is_the_lock_export_of_the_group(self):
        text = (DOCKERFILE.parent / "native_cad_deps" / "requirements.txt").read_text(encoding="utf-8")
        assert "uv export --frozen --no-emit-project --no-dev --no-annotate -o requirements.txt" in text.splitlines()[1]
        pins = dict(re.findall(r"(?m)^([A-Za-z0-9._-]+)==([^\s;]+)", text))
        assert pins == self._group_closure()
        assert {"boto3", "botocore", "s3transfer", "urllib3"} <= set(pins)

    def test_every_pin_has_a_hash_and_the_stage_installs_it_by_hash(self):
        text = (DOCKERFILE.parent / "native_cad_deps" / "requirements.txt").read_text(encoding="utf-8")
        blocks = [b for b in re.split(r"(?m)^(?=[A-Za-z0-9])", text) if b.strip() and not b.startswith("#")]
        assert blocks and all(re.search(r"--hash=sha256:[0-9a-f]{64}", block) for block in blocks)
        install = [i for i in _cad_stage() if i.startswith("RUN python -m pip install")]
        assert len(install) == 2
        assert "-r requirements.txt" in install[0] and "-r requirements-native-cad.txt" in install[1]
        for line in install:
            assert "--require-hashes" in line and "--no-deps" in line and "--only-binary=:all:" in line
        assert "COPY native_cad_deps/requirements.txt ./requirements-native-cad.txt" in _cad_stage()


BUNDLED_LIBPYTHON = ("libpython3.12.so", "libpython3.12.so.1.0", "libpython3.so")


@pytest.mark.unit
class TestTheBundledPythonRuntimeIsRemoved:
    """The wheel bundles an older libpython that image scans flag; the converter uses the image's own."""

    def _install_steps(self):
        layers = [i for i in _cad_stage() if i.startswith("RUN ") and "/opt/cad-venv/bin/pip install" in i]
        assert len(layers) == 1, layers
        return [s.strip() for s in layers[0][len("RUN "):].split("&&")]

    def _deletions(self):
        return [s for s in self._install_steps() if s.startswith("rm -f ") and "libpython" in s]

    def test_exactly_the_three_bundled_files_are_deleted_in_the_install_layer(self):
        deletions = self._deletions()
        assert len(deletions) == 1, deletions
        names = re.findall(r'"\$\{HOOPS\}/([^"]+)"', deletions[0])
        assert sorted(names) == sorted(BUNDLED_LIBPYTHON), deletions[0]
        assert 'HOOPS="$(' in " ".join(self._install_steps()) and "/omni/converter/hoops" in " ".join(self._install_steps())

    def test_the_build_fails_when_a_file_is_not_where_expected(self):
        steps = self._install_steps()
        delete = next(n for n, s in enumerate(steps) if s.startswith("rm -f ") and "libpython" in s)
        checked = [s for s in steps[:delete] if s.startswith("test -f ")]
        joined = " ".join(checked)
        for name in BUNDLED_LIBPYTHON:
            assert f'"${{HOOPS}}/{name}"' in joined, name
        assert not any(s.endswith("|| true") for s in steps), steps

    def test_the_converter_is_run_after_the_deletion_so_a_needed_file_fails_the_build(self):
        steps = self._install_steps()
        delete = next(n for n, s in enumerate(steps) if s.startswith("rm -f ") and "libpython" in s)
        after = steps[delete + 1:]
        assert any("usd-convert-cad --help" in s for s in after), after
        assert any("import omni.converter.hoops" in s for s in after), after


BUILT_IMAGE = os.environ.get("VAMS_BATCH_CAD_IMAGE")
STEP_FIXTURE = (
    pathlib.Path(__file__).resolve().parents[4]
    / "genAi" / "cadStepAgent" / "evaluation" / "fixtures" / "plate-40x40x10.step"
)


@pytest.mark.skipif(not BUILT_IMAGE, reason="set VAMS_BATCH_CAD_IMAGE to a built batch-cad image to run")
class TestTheBuiltImageUsesItsOwnLibpython:
    """Needs Docker and an image built with `docker build --target batch-cad`; runs the real converter."""

    def _run(self, script):
        out = subprocess.run(
            ["docker", "run", "--rm", "--user", "10001:10001", "-v", f"{STEP_FIXTURE}:/in/plate.step:ro",
             "--entrypoint", "sh", BUILT_IMAGE, "-c", script],
            capture_output=True, text=True, timeout=600,
        )
        return out.returncode, out.stdout + out.stderr

    def test_no_bundled_libpython_is_left_in_the_converter_environment(self):
        rc, out = self._run("find /opt/cad-venv -name 'libpython*'")
        assert rc == 0 and out.strip() == "", out

    def test_a_real_step_conversion_loads_only_the_interpreters_libpython(self):
        rc, out = self._run(
            "cp /in/plate.step /tmp/plate.step && LD_DEBUG=libs /opt/cad-venv/bin/usd-convert-cad "
            "-i /tmp/plate.step -o /tmp/p.usdc 2>&1; echo rc=$?"
        )
        assert "rc=0" in out, out[-2000:]
        assert "Total Meshes in USD = 1" in out, out[-2000:]
        loaded = set(re.findall(r"calling init: (\S*libpython\S*)", out))
        assert loaded == {"/usr/local/bin/../lib/libpython3.12.so.1.0"}, loaded
