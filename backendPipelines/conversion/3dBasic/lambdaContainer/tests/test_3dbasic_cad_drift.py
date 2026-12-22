#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The native CAD copies are held to each other, and the images that never read CAD to a clean import graph.

- ``lambdaContainer/cad_formats.py`` (the worker), ``lambda/cadFormats.py`` and ``lambda/computeTier.py`` (the
  launcher) and the CDK constants of ``conversion3dBasicLauncherFunctions.ts`` hold the same extension sets,
  memory factors, refusal text and job-size ladder;
- the worker's copy of the location rule that leaves out another asset's files is the core rule
  (``backend/backend/common/assetLocations.py``);
- no module of the Lambda function or of the standard Batch task imports the CAD modules, so those two
  images only carry them as files they never read.
"""

import ast
import importlib.util
import io
import os
import re
import sys

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_CONTAINER = os.path.dirname(_HERE)
_REPO = os.path.abspath(os.path.join(_CONTAINER, "..", "..", "..", ".."))
_LAUNCHER = os.path.join(os.path.dirname(_CONTAINER), "lambda")
_TS = os.path.join(_REPO, "infra", "lib", "nestedStacks", "pipelines", "conversion", "3dBasic", "lambdaBuilder",
                   "conversion3dBasicLauncherFunctions.ts")
_CORE = os.path.join(_REPO, "backend", "backend", "common", "assetLocations.py")
_CORE_PATTERNS = os.path.join(_REPO, "backend", "backend", "common", "s3PathPatterns.py")

for _path in (_CONTAINER, _LAUNCHER):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import cad_formats  # noqa: E402
import cadFormats  # noqa: E402
import computeTier  # noqa: E402
import native_cad  # noqa: E402

MB = 1024 ** 2


def _ts_extensions(name):
    text = open(_TS, encoding="utf-8").read()
    match = re.search(rf'export const {name} =\s*"([^"]+)";', text)
    assert match, name
    return set(match.group(1).split(","))


@pytest.mark.unit
class TestTheExtensionSets:
    def test_the_container_and_the_launcher_hold_the_same_sets(self):
        assert cad_formats.NATIVE_CAD_EXTENSIONS == cadFormats.NATIVE_CAD_EXTENSIONS
        assert cad_formats.AUTOCAD_REVIT_EXTENSIONS == cadFormats.AUTOCAD_REVIT_EXTENSIONS
        assert cad_formats.REVIT_EXTENSIONS == cadFormats.REVIT_EXTENSIONS

    def test_the_cdk_lists_are_the_sets(self):
        assert _ts_extensions("CONVERSION_3D_BASIC_NATIVE_CAD_EXTENSIONS") == set(cad_formats.NATIVE_CAD_EXTENSIONS)
        assert _ts_extensions("CONVERSION_3D_BASIC_AUTOCAD_REVIT_EXTENSIONS") == set(
            cad_formats.AUTOCAD_REVIT_EXTENSIONS)

    def test_the_sets_are_not_empty_and_do_not_overlap(self):
        assert len(cad_formats.NATIVE_CAD_EXTENSIONS) >= 20
        assert not (cad_formats.NATIVE_CAD_EXTENSIONS & cad_formats.AUTOCAD_REVIT_EXTENSIONS)

    def test_step_stays_on_the_existing_step_path(self):
        assert not ({".step", ".stp"} & cad_formats.ALL_CAD_EXTENSIONS)

    def test_no_cad_extension_is_one_the_existing_formats_read(self):
        source = open(os.path.join(_CONTAINER, "lambda.py"), encoding="utf-8").read()
        supported = ast.literal_eval(re.search(r"(?ms)^SUPPORTED_INPUT_FORMATS = (\{.*?\})\n", source).group(1))
        assert not (set(supported) & cad_formats.ALL_CAD_EXTENSIONS)

    @pytest.mark.parametrize("name", ["a.prt", "A.SLDPRT", "dir/x.CATProduct", "u.prt.16", "U.ASM.3", "m.x_t",
                                      "m.xmt_txt", "b.rvt", "c.dxf", "d.jt", "e.ifc", "f.iges", "g.stl", "h",
                                      "i.prt.x", ".prt"])
    def test_the_extension_reading_is_the_same_in_both(self, name):
        assert cad_formats.cad_extension(name) == cadFormats.cad_extension(name)
        extension = cad_formats.cad_extension(name)
        assert cad_formats.family(extension) == cadFormats.family(extension)

    def test_a_versioned_creo_name_reads_as_its_part_extension(self):
        assert cad_formats.cad_extension("upper1.prt.16") == ".prt"
        assert cad_formats.cad_extension("big.asm.2") == ".asm"
        assert cad_formats.cad_extension("model.stl") == ".stl"


@pytest.mark.unit
class TestTheSizeCheck:
    def test_the_constants_are_equal(self):
        for name in ("BASE_MEMORY_BYTES", "NATIVE_MEMORY_FACTOR", "AUTOCAD_MEMORY_FACTOR", "REVIT_MEMORY_FACTOR",
                     "MEMORY_USABLE_FRACTION", "REVIT_MAX_BYTES"):
            assert getattr(cad_formats, name) == getattr(cadFormats, name), name
        assert cad_formats.MEMORY_FACTORS == cadFormats.MEMORY_FACTORS

    def test_the_job_size_ladder_is_the_one_the_pipeline_uses(self):
        assert cad_formats.JOB_SIZES == computeTier.JOB_SIZES
        source = open(os.path.join(_CONTAINER, "size_check.py"), encoding="utf-8").read()
        assert "BATCH_TASK_SIZES = ((4, 30 * 1024), (8, 60 * 1024), (16, 120 * 1024))" in source

    @pytest.mark.parametrize("extension", [".sldprt", ".dwg", ".rvt", ".ifc", ".prt"])
    @pytest.mark.parametrize("memory_mib", [30 * 1024, 60 * 1024, 120 * 1024])
    def test_the_limits_are_equal(self, extension, memory_mib):
        assert cad_formats.memory_limit_bytes(extension, memory_mib * MB) == \
            cadFormats.memory_limit_bytes(extension, memory_mib * MB)

    def test_the_refusal_text_is_equal(self):
        for extension, size, limit in ((".sldasm", 900 * MB, 500 * MB), (".dwg", 700 * MB, 520 * MB),
                                       (".dxf", 300 * MB, 250 * MB), (".dxf", 2287070086, 2287070085),
                                       (".rvt", 3 * 1024 ** 3, 0), (".rvt", 400 * MB, 300 * MB)):
            assert cad_formats.refusal_text("m" + extension, extension, size, limit, 16, 120) == \
                cadFormats.refusal_text("m" + extension, extension, size, limit, 16, 120)

    def test_the_dwg_dxf_time_cap_and_the_timeout_are_equal(self):
        assert cad_formats.AUTOCAD_MAX_BYTES == cadFormats.AUTOCAD_MAX_BYTES
        assert cad_formats.ATTEMPT_TIMEOUT_SECONDS == cadFormats.ATTEMPT_TIMEOUT_SECONDS

    def test_the_memory_limits_follow_the_documented_factors(self):
        # (0.9 x 30 GiB - 1.5 GiB) / 50 per byte
        usable = int(30 * 1024 * MB * 0.9) - 1536 * MB
        assert cad_formats.memory_limit_bytes(".sldprt", 30 * 1024 * MB) == usable // 50
        assert cad_formats.memory_limit_bytes(".rvt", 30 * 1024 * MB) == usable // 75
        assert cad_formats.memory_limit_bytes(".stl", 30 * 1024 * MB) == 0

    def test_a_revit_file_never_gets_a_limit_of_2_gib_or_more(self):
        assert cad_formats.memory_limit_bytes(".rvt", 10 ** 15) == cad_formats.REVIT_MAX_BYTES - 1
        assert cad_formats.memory_limit_bytes(".sldprt", 10 ** 15) > cad_formats.REVIT_MAX_BYTES

    def test_the_required_memory_admits_the_input(self):
        for extension in (".sldprt", ".rvt", ".dwg"):
            for size in (10 * MB, 240 * MB):
                required = cad_formats.required_memory_bytes(extension, size)
                assert cad_formats.memory_limit_bytes(extension, required) >= size - 1


@pytest.mark.unit
class TestTheLocationRule:
    def _tree(self, path):
        return ast.parse(io.open(path, encoding="utf-8").read())

    def _function(self, path, name):
        found = [n for n in self._tree(path).body if isinstance(n, ast.FunctionDef) and n.name == name]
        assert len(found) == 1, f"{name} not defined once at the top of {path}"
        node = found[0]
        body = node.body[1:] if node.body and isinstance(node.body[0], ast.Expr) and isinstance(
            getattr(node.body[0], "value", None), ast.Constant) else node.body
        return ast.dump(ast.Module(body=body, type_ignores=[])), [a.arg for a in node.args.args]

    def _constant(self, path, name):
        for node in self._tree(path).body:
            if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == name for t in node.targets):
                return ast.literal_eval(node.value)
        raise AssertionError(f"{name} is not assigned at the top of {path}")

    @pytest.mark.parametrize("name", ["normalize_location", "_is_preview_of", "contains"])
    def test_the_worker_copy_is_the_core_rule(self, name):
        copy = os.path.join(_CONTAINER, "native_cad.py")
        assert self._function(copy, name) == self._function(_CORE, name)

    def test_the_preview_marker_is_the_core_marker(self):
        copy = os.path.join(_CONTAINER, "native_cad.py")
        assert self._constant(copy, "PREVIEW_FILE_PATTERN") == self._constant(_CORE_PATTERNS, "PREVIEW_FILE_PATTERN")


@pytest.mark.unit
class TestTheOtherImagesNeverImportTheWorker:
    CAD_MODULES = {"cad_formats", "native_cad", "native_cad_entry"}

    @pytest.mark.parametrize("module", ["lambda.py", "batch_entry.py", "size_check.py", "conversion_service.py",
                                        "conversion_worker.py", "referenced_files.py", "units_axes.py",
                                        "usd_io.py", "model_formats.py"])
    def test_a_module_the_lambda_or_standard_batch_runs_imports_no_cad_module(self, module):
        tree = ast.parse(open(os.path.join(_CONTAINER, module), encoding="utf-8").read())
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        assert not (imported & self.CAD_MODULES), module

    def test_the_cad_modules_import_no_boto3_or_trimesh(self):
        for module in ("cad_formats.py",):
            tree = ast.parse(open(os.path.join(_CONTAINER, module), encoding="utf-8").read())
            names = {alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import)
                     for alias in node.names}
            assert not (names & {"boto3", "trimesh", "botocore"}), module

    def test_the_dockerfile_starts_the_worker_only_in_the_cad_target(self):
        stages = {}
        current = None
        for line in open(os.path.join(_CONTAINER, "Dockerfile"), encoding="utf-8").read().splitlines():
            if line.startswith("FROM ") and " AS " in line:
                current = line.rsplit(" AS ", 1)[1].strip()
                stages[current] = []
            elif current:
                stages[current].append(line)
        assert any("native_cad_entry.py" in line for line in stages["batch-cad"])
        for other in ("batch", "lambda", "base-with-code", "assimp-builder"):
            assert not any("native_cad" in line for line in stages[other]), other
