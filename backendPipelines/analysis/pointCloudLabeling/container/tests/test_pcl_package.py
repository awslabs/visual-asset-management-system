# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The package's files, its write paths, its self-check and its build files."""

import ast
import json
import os
import re
import sys

import pytest
from conftest import PACKAGE, pcl

pytestmark = pytest.mark.unit

EXPECTED_MODULES = {"__init__", "__main__", "attributes", "backend", "definition", "errors", "ingest",
                    "preflight", "report", "s3io", "sidecar", "weights"}
# Names a file of the upstream source tree owns at the top of src/ or inside its package.
UPSTREAM_OWNED = {"pointcloud_detect", "cli", "config", "inference", "io_readers", "models", "output",
                  "pipeline", "postprocessing", "preprocessing", "streaming", "tiling", "memory"}


def test_the_vams_files_are_present_and_own_no_upstream_name(container_dir, package_dir):
    present = {n[:-3] for n in os.listdir(package_dir) if n.endswith(".py")}
    assert EXPECTED_MODULES <= present
    assert not (present & (UPSTREAM_OWNED - {"__init__"}))
    src = os.path.join(container_dir, "src")
    tracked_in_src = {n for n in os.listdir(src) if not n.startswith(".") and n != "__pycache__"}
    assert PACKAGE in tracked_in_src
    assert os.path.exists(os.path.join(container_dir, "buildspec.yml"))


def test_gitignore_ignores_only_synced_files(container_dir):
    lines = open(os.path.join(container_dir, ".gitignore"), encoding="utf-8").read().splitlines()
    rules = [line for line in lines if line.strip() and not line.startswith("#")]
    assert "/src/*" in rules and "!/src/vams_pointcloud_labeling/" in rules
    assert rules.index("/src/*") < rules.index("!/src/vams_pointcloud_labeling/")
    for synced in ("Dockerfile.gpu", ".synced-commit", "uv.lock", "pyproject.toml"):
        assert synced in rules
    assert "tests" not in " ".join(rules) and "__main__" not in " ".join(rules)


def test_buildspec_builds_the_gpu_dockerfile_with_max_jobs(container_dir):
    text = open(os.path.join(container_dir, "buildspec.yml"), encoding="utf-8").read()
    assert "-f Dockerfile.gpu" in text and "--build-arg MAX_JOBS=${MAX_JOBS}" in text
    assert "IMAGE_TAG was not supplied" in text


READ_ONLY_PATHS = {"/app/src/.synced-commit", "/app/.synced-commit"}
WRITABLE_PREFIXES = ("/tmp", "/scratch")


def test_only_tmp_and_scratch_are_written(package_dir):
    offenders = []
    for name in sorted(os.listdir(package_dir)):
        if not name.endswith(".py"):
            continue
        tree = ast.parse(open(os.path.join(package_dir, name), encoding="utf-8").read())
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                value = node.value
                if re.match(r"^/(app|opt|home|usr|var|root|etc|srv|mnt)\b", value) and value not in READ_ONLY_PATHS:
                    offenders.append((name, value))
    assert offenders == []
    source = open(os.path.join(package_dir, "__main__.py"), encoding="utf-8").read()
    assert 'WORK_ROOT = "/tmp"' in source
    assert "os.chdir" not in source


def test_the_synced_dockerfile_matches_the_runtime_assumptions_when_present(container_dir):
    path = os.path.join(container_dir, "Dockerfile.gpu")
    if not os.path.exists(path):
        pytest.skip("Dockerfile.gpu is synced at synth and absent from a fresh checkout")
    text = open(path, encoding="utf-8").read()
    assert re.search(r"^USER 999", text, re.M) and "/scratch" in text
    assert "PYTHONPATH=/app/src" in text and re.search(r"^COPY src/ \./src/", text, re.M)
    assert "chmod -R a+rX,go-w /app/src" in text


def test_the_package_has_no_third_party_import_beyond_boto3(package_dir):
    allowed = {"boto3", "botocore", "pointcloud_detect", "mmdet3d", "mmengine", "numpy", "torch"}
    stdlib = set(sys.stdlib_module_names)
    for name in sorted(os.listdir(package_dir)):
        if not name.endswith(".py"):
            continue
        tree = ast.parse(open(os.path.join(package_dir, name), encoding="utf-8").read())
        for node in ast.walk(tree):
            modules = []
            if isinstance(node, ast.Import):
                modules = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                modules = [node.module]
            for module in modules:
                top = module.split(".")[0]
                assert top in stdlib or top in allowed or top == PACKAGE, f"{name} imports {module}"


def test_heavy_libraries_are_imported_lazily_by_the_entry_module(package_dir):
    tree = ast.parse(open(os.path.join(package_dir, "__main__.py"), encoding="utf-8").read())
    heavy = {"torch", "mmdet3d", "mmengine", "pointcloud_detect", "numpy"}
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [a.name for a in node.names] + ([node.module] if isinstance(node, ast.ImportFrom) and node.module else [])
            assert not any(n.split(".")[0] in heavy for n in names)


def test_every_boto3_client_takes_the_adaptive_retry_config(package_dir):
    for name in sorted(os.listdir(package_dir)):
        if not name.endswith(".py"):
            continue
        tree = ast.parse(open(os.path.join(package_dir, name), encoding="utf-8").read())
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr in ("client", "resource") \
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "boto3":
                assert any(k.arg == "config" for k in node.keywords), f"{name}:{node.lineno}"


def test_no_log_call_renders_the_definition_object(package_dir):
    tree = ast.parse(open(os.path.join(package_dir, "__main__.py"), encoding="utf-8").read())
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in (
                "debug", "info", "warning", "error", "exception", "critical"):
            for arg in node.args:
                bare = [arg] if isinstance(arg, ast.Name) else [
                    fv.value for fv in ast.walk(arg) if isinstance(fv, ast.FormattedValue)]
                assert not any(isinstance(b, ast.Name) and b.id in ("definition", "params") for b in bare)


def test_run_logs_the_job_name_and_not_the_token_before_the_first_stage(up, caplog):
    main = pcl("__main__")

    class Stop(Exception):
        pass

    class Stages(list):
        def pop(self, *_):
            raise Stop()

    caplog.set_level("DEBUG")
    params = {"jobName": "named-job", "externalSfnTaskToken": "SECRET-TOKEN", "stages": Stages([{}])}
    with pytest.raises(Stop):
        main.run(params)
    assert "named-job" in caplog.text and "SECRET-TOKEN" not in caplog.text
    assert "externalSfnTaskToken" not in caplog.text


def test_self_check_runs_with_stand_ins(up, capsys):
    assert pcl("__main__").main(["prog", "--self-check"]) == 0
    report = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert report["selfCheck"] == "ok" and report["weightsOnly"] == "1" and report["upstreamNames"] == "ok"


def test_self_check_names_the_first_failure(up, capsys):
    up.torch.cuda.is_available = lambda: False
    assert pcl("__main__").main(["prog", "--self-check"]) == 12
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1])["exitCode"] == 12


def test_the_exit_codes_are_the_documented_set(up):
    errors = pcl("errors")
    assert (errors.EXIT_NO_WEIGHTS, errors.EXIT_WEIGHTS_NOT_PLAIN, errors.EXIT_GPU_RUNTIME,
            errors.EXIT_FORMAT_MISMATCH, errors.EXIT_INPUT_TOO_LARGE, errors.EXIT_OUT_OF_MEMORY,
            errors.EXIT_WEIGHTS_SHA_MISMATCH, errors.EXIT_CLASS_META, errors.EXIT_TILE_PLAN_TOO_LONG) == (
        10, 11, 12, 13, 14, 15, 16, 17, 18)
    assert errors.classify_exception(MemoryError()).exit_code == 15
    assert errors.classify_exception(ValueError("x")).exit_code == 1
    assert errors.classify_exception(FileNotFoundError("missing.pth")).exit_code == 1


@pytest.mark.skipif(not os.environ.get("PCL_UPSTREAM_SRC"), reason="set PCL_UPSTREAM_SRC to the upstream src folder")
def test_the_config_and_frames_match_the_real_upstream(monkeypatch):
    """Runs against the real upstream config models and rotation table (needs pydantic and numpy)."""
    pytest.importorskip("pydantic")
    np = pytest.importorskip("numpy")
    pytest.importorskip("orjson")
    for name in [n for n in sys.modules if n == "pointcloud_detect" or n.startswith("pointcloud_detect.")]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.syspath_prepend(os.environ["PCL_UPSTREAM_SRC"])
    from pointcloud_detect.config import PipelineConfig
    from pointcloud_detect.preprocessing import COORD_TRANSFORMS

    sidecar = pcl("sidecar")
    ingest = pcl("ingest")
    options = pcl("definition").RunOptions()
    config = ingest.build_config(PipelineConfig, options, "/tmp/x/model.pth", "/tmp/x/out", 5_000_000)
    assert config.model.segmentation.enabled is False and config.output.include_segmentation is False
    assert config.inference.device == "cuda:0" and config.model.mode == "indoor"
    assert config.preprocessing.max_points == 5_000_000
    for name, matrix in sidecar.FRAME_MATRICES.items():
        assert np.array_equal(np.array(matrix, dtype=float), COORD_TRANSFORMS[name])
