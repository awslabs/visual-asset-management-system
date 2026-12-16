# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Process environment hardening and the GPU runtime pre-flight."""

import importlib
import logging
import os

from .errors import GpuRuntimeError, WeightsNotPlainError

logger = logging.getLogger("vams_pointcloud_labeling")

WEIGHTS_ONLY_ENV = "TORCH_FORCE_WEIGHTS_ONLY_LOAD"
NO_WEIGHTS_ONLY_ENV = "TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD"
NONCOMMERCIAL_ENV = "ALLOW_NONCOMMERCIAL_WEIGHTS"

# Modules whose import proves the native stack is present. Each is imported with no fallback.
REQUIRED_MODULES = ("torch", "mmcv.ops", "mmdet3d", "MinkowskiEngine")

# Where the image may carry the commit the upstream sources were synced at. Read only.
SYNCED_COMMIT_PATHS = ("/app/src/.synced-commit", "/app/.synced-commit")


def harden_environment(work_dir, allow_noncommercial, environ=None):
    """Set the process environment this run depends on, and refuse a run where weights-only is not in force.

    ``TORCH_FORCE_WEIGHTS_ONLY_LOAD`` is assigned, not defaulted, so a value already in the environment
    cannot turn it off. The opposite switch is removed. The opt-in variable is set only when the deployer
    turned it on. The home and cache folders point into the work folder, the only writable place.
    """
    environ = os.environ if environ is None else environ
    environ[WEIGHTS_ONLY_ENV] = "1"
    if environ.get(WEIGHTS_ONLY_ENV) != "1":
        raise WeightsNotPlainError("Weights-only loading could not be enforced for this process.")
    environ.pop(NO_WEIGHTS_ONLY_ENV, None)
    if allow_noncommercial:
        environ[NONCOMMERCIAL_ENV] = "1"
    else:
        environ.pop(NONCOMMERCIAL_ENV, None)
    for name, sub in (("HOME", "home"), ("XDG_CACHE_HOME", "cache"), ("TORCH_HOME", "torch")):
        folder = os.path.join(work_dir, sub)
        os.makedirs(folder, exist_ok=True)
        environ[name] = folder
    return environ


def read_synced_commit(paths=SYNCED_COMMIT_PATHS):
    """The first line of the first readable synced-commit file, or an empty string when the image has none."""
    for path in paths:
        try:
            with open(path, "r", encoding="utf-8") as handle:
                return handle.readline().strip()[:80]
        except OSError:
            continue
    return ""


def run_preflight(import_module=importlib.import_module, require_cuda=True, synced_commit_paths=SYNCED_COMMIT_PATHS):
    """Import the native stack, require a GPU and resolve the model config folder.

    Raises GpuRuntimeError (exit 12) naming the first thing that is missing. Returns a report dictionary.
    """
    report = {"modules": {}, "cuda": False, "configsDir": "", "syncedCommit": ""}
    modules = {}
    for name in REQUIRED_MODULES:
        try:
            modules[name] = import_module(name)
        except Exception as error:
            raise GpuRuntimeError(
                f"The GPU runtime is not usable: importing {name} failed ({type(error).__name__}).",
                error_name="GpuRuntimeUnavailable") from error
        report["modules"][name] = "ok"

    if require_cuda:
        try:
            available = bool(modules["torch"].cuda.is_available())
        except Exception as error:
            raise GpuRuntimeError(
                f"The GPU runtime is not usable: the CUDA check failed ({type(error).__name__}).",
                error_name="GpuRuntimeUnavailable") from error
        if not available:
            raise GpuRuntimeError(
                "The GPU runtime is not usable: torch reports no CUDA device.", error_name="GpuRuntimeUnavailable")
    report["cuda"] = require_cuda

    try:
        backend_module = import_module("pointcloud_detect.backends.mmdet3d")
        report["configsDir"] = "resolved" if backend_module._find_mmdet3d_configs_dir() else ""
    except Exception as error:
        raise GpuRuntimeError(
            f"The GPU runtime is not usable: the mmdetection3d model configs were not found ({type(error).__name__}).",
            error_name="GpuRuntimeUnavailable") from error

    report["syncedCommit"] = read_synced_commit(synced_commit_paths)
    logger.info("Upstream synced commit: %s", report["syncedCommit"] or "not present in the image")
    return report
