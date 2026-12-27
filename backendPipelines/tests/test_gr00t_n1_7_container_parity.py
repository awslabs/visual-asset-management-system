#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The GR00T N1.7 container keeps the N1.5 container's shared code byte-identical.

The N1.7 image is its own build context (``genAi/nvidia/gr00t/containerN1.7``), so it carries copies of the N1.5
container's modules: the S3 download with the nested-asset exclusion, the path confinement, the base-model owner
allowlist, the periodic checkpoint sync, the definition logging and the child-process capture. A fix to one copy
that misses the other is a defect in one pipeline only, so each shared function or class is listed here and
compared as source text (no import: both copies use the same module names). Remove this file with the N1.5
container.
"""

import ast
import os

import pytest

_GR00T = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "genAi", "nvidia", "gr00t"))
N1_5 = os.path.join(_GR00T, "container")
N1_7 = os.path.join(_GR00T, "containerN1.7")

SHARED = {
    "__main__.py": (
        "INPUT_DIR", "OUTPUT_DIR", "HF_CACHE_BASE", "MODE_FINETUNE", "MODE_EVALUATE", "CHECKPOINT_DIR",
        "describe_definition_source", "describe_definition", "load_pipeline_definition", "parse_s3_uri",
        "PREVIEW_FILE_PATTERN", "normalize_location", "_is_preview_of", "contains", "nested_locations_of_root",
        "held_by_nested", "NESTED_LOCATIONS_UNKNOWN", "run_nested_locations", "require_nested_locations",
        "_ENCODED_PATH_SYNTAX", "MAX_CHECKPOINT_FOLDER_BYTES", "_s3_prefix_of", "_glob_literal",
        "nested_exclude_args", "remove_nested_files", "sync_without_nested", "validate_checkpoint_folder",
        "resolve_checkpoint_folder", "download_checkpoint_from_s3", "download_asset_from_s3",
        "require_dataset_outside_nested", "upload_output_to_s3", "log_free_space",
        "CHECKPOINT_UPLOAD_INTERVAL_SECONDS", "CHECKPOINT_UPLOAD_JOIN_SECONDS", "PeriodicOutputUpload",
        "ALLOWED_BASE_MODEL_OWNERS", "ADDITIONAL_BASE_MODEL_OWNERS_ENV", "_MODEL_PATH_SEGMENT",
        "allowed_base_model_owners", "validate_base_model_path", "AssetConfigurationError",
        "load_asset_config_file", "_reject_unusable_relative_path", "resolve_asset_relative_path",
        "resolve_config", "find_latest_checkpoint",
    ),
    "model_manager.py": (
        "WEIGHT_EXTENSIONS", "NETWORK_FILESYSTEMS", "_repo_cache_dir", "_has_cached_repo",
        "warn_if_cache_is_not_shared", "_has_cached_models", "_s3_prefix_exists", "_restore_from_s3",
        "ensure_models_cached", "backup_cache_to_s3",
    ),
    "inference.py": ("_TAIL_LINES", "_TAIL_LINE_CHARS", "_run_streaming"),
    "evaluation.py": ("_NOISE", "_as_float", "diagnostic_tail", "log_hardware_context", "_last_redraw",
                      "_run_streaming"),
}
# Files copied whole.
IDENTICAL_FILES = ("manifest_io.py", "buildspec.yml")


def _definitions(path):
    """Top-level function, class and assignment sources of a module, by name."""
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    found = {}
    for node in ast.parse(text).body:
        names = []
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            names = [node.name]
        elif isinstance(node, ast.Assign):
            names = [target.id for target in node.targets if isinstance(target, ast.Name)]
        for name in names:
            found[name] = ast.get_source_segment(text, node)
    return found


@pytest.mark.unit
@pytest.mark.parametrize("module, name", [(m, n) for m, names in SHARED.items() for n in names])
def test_shared_definition_is_identical(module, name):
    n1_5 = _definitions(os.path.join(N1_5, module))
    n1_7 = _definitions(os.path.join(N1_7, module))
    assert name in n1_5, f"{name} is no longer in the N1.5 {module}; update this list"
    assert name in n1_7, f"{name} is missing from the N1.7 {module}"
    assert n1_7[name] == n1_5[name], f"{module}:{name} differs between the N1.5 and N1.7 containers"


@pytest.mark.unit
@pytest.mark.parametrize("name", IDENTICAL_FILES)
def test_copied_file_is_identical(name):
    with open(os.path.join(N1_5, name), "rb") as a, open(os.path.join(N1_7, name), "rb") as b:
        assert a.read() == b.read()


@pytest.mark.unit
def test_the_list_is_not_vacuous():
    """CONTROL: a list that names nothing would pass every case above."""
    assert sum(len(names) for names in SHARED.values()) >= 60
