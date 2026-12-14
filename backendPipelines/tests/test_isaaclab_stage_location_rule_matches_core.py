# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Isaac Lab's staging of ``stageAssetPaths`` decides which keys a nested asset holds with the core location
rule.

A pipeline function and container cannot import ``backend/``, so openPipeline and the container's staging
module repeat ``normalize_location``, ``_is_preview_of``, ``contains``, ``candidate_locations`` and
``deeper_holder`` from ``backend/backend/common/assetLocations.py``. This test compares each copy's code with
the core function (docstrings aside) and the preview marker with the core constant, so a change to the core
rule that is not made here too fails. ``nested_locations_of_root``, which reads the manifest's
``assetNestedLocations``, is the Cosmos pipelines' reader; ``stage_root_nested_locations``, the rule for a path
naming one file of the asset (``run_asset_file_path_problem``) and the two refusal texts are the same in both
Isaac Lab copies, and the unknown-list text names the causes the Cosmos text names.

Durable (root CLAUDE.md Rule 13): a copy can drift on any edit to the core rule or to the pipeline.
"""

import ast
import io
import os

import pytest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_CORE = os.path.join(_REPO_ROOT, "backend", "backend", "common", "assetLocations.py")
_CORE_PATTERNS = os.path.join(_REPO_ROOT, "backend", "backend", "common", "s3PathPatterns.py")
_ISAAC = os.path.join(_REPO_ROOT, "backendPipelines", "simulation", "isaacLabTraining")
_COPIES = [
    os.path.join(_ISAAC, "lambda", "openPipeline.py"),
    os.path.join(_ISAAC, "container", "utils", "aws", "staging.py"),
]
_IDS = ["isaaclab-lambda", "isaaclab-container"]
_COSMOS_READER = os.path.join(_REPO_ROOT, "backendPipelines", "genAi", "nvidia", "cosmos", "3", "lambda",
                              "vamsExecuteCosmos3Pipeline.py")
_RULE = ["normalize_location", "_is_preview_of", "contains", "candidate_locations", "deeper_holder"]


def _tree(path):
    return ast.parse(io.open(path, encoding="utf-8").read())


def _function(path, name):
    found = [n for n in _tree(path).body if isinstance(n, ast.FunctionDef) and n.name == name]
    assert len(found) == 1, f"{name} not defined once at the top of {path}"
    node = found[0]
    body = node.body[1:] if node.body and isinstance(node.body[0], ast.Expr) and isinstance(
        getattr(node.body[0], "value", None), ast.Constant) else node.body
    return ast.dump(ast.Module(body=body, type_ignores=[])), ast.dump(node.args)


def _constant(path, name):
    for node in _tree(path).body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError(f"{name} is not assigned at the top of {path}")


@pytest.mark.parametrize("copy", _COPIES, ids=_IDS)
@pytest.mark.parametrize("name", _RULE)
def test_the_isaaclab_copy_of_the_location_rule_is_the_core_rule(copy, name):
    assert _function(copy, name) == _function(_CORE, name)


@pytest.mark.parametrize("copy", _COPIES, ids=_IDS)
def test_the_isaaclab_preview_marker_is_the_core_marker(copy):
    assert _constant(copy, "PREVIEW_FILE_PATTERN") == _constant(_CORE_PATTERNS, "PREVIEW_FILE_PATTERN")


@pytest.mark.parametrize("copy", _COPIES, ids=_IDS)
def test_the_isaaclab_manifest_reader_is_the_cosmos_reader(copy):
    assert _function(copy, "nested_locations_of_root") == _function(_COSMOS_READER, "nested_locations_of_root")


def test_both_isaaclab_copies_refuse_an_unknown_list_with_the_same_reason():
    assert _constant(_COPIES[1], "NESTED_LOCATIONS_UNKNOWN") == _constant(_COPIES[0], "NESTED_LOCATIONS_UNKNOWN")
    assert "{}" in _constant(_COPIES[0], "NESTED_LOCATIONS_UNKNOWN")


def test_both_isaaclab_copies_refuse_a_nested_file_with_the_same_reason():
    assert _constant(_COPIES[1], "NESTED_FILE_REFUSED") == _constant(_COPIES[0], "NESTED_FILE_REFUSED")
    assert _constant(_COPIES[0], "NESTED_FILE_REFUSED").count("{}") == 2


_CORE_ATTRIBUTION = os.path.join(_REPO_ROOT, "backend", "backend", "common", "fileAttribution.py")
# Every name the unknown-list text is given: the Lambda's settings and the container's job configuration fields.
_UNKNOWN_LIST_SETTINGS = ["stageAssetPaths", "checkpointPath", "customEnvironmentPath", "Checkpoint discovery",
                          "policyS3Uri", "customEnvironmentS3Uri"]
# Both copies report a refusal as the task failure cause, which Step Functions holds to 256 characters.
_TASK_FAILURE_CAUSE_LIMIT = 256


def test_the_unknown_list_refusal_names_the_causes_and_fits_the_task_failure_cause():
    message = _constant(_COPIES[0], "NESTED_LOCATIONS_UNKNOWN")
    bound = f"{_constant(_CORE_ATTRIBUTION, 'MAX_MANIFEST_NESTED_LOCATIONS'):,}"
    assert "assetLocationIndex migration step" in message and "run again" in message
    assert f"more than {bound} are stored there" in message
    assert max(len(message.format(name)) for name in _UNKNOWN_LIST_SETTINGS) <= _TASK_FAILURE_CAUSE_LIMIT


def test_both_isaaclab_copies_hold_a_path_to_one_file_of_the_asset_to_the_same_rule():
    assert _function(_COPIES[1], "run_asset_file_path_problem") == _function(_COPIES[0], "run_asset_file_path_problem")
    for name in ("_RUN_ASSET_FILE_PATH_FORBIDDEN", "_RUN_ASSET_FILE_PATH_SCHEME", "_RUN_ASSET_FILE_PATH_ENCODED",
                 "MAX_STAGE_ASSET_PATH_LENGTH"):
        assert _constant(_COPIES[1], name) == _constant(_COPIES[0], name), name


def test_both_isaaclab_copies_find_the_staged_assets_record_alike():
    assert _function(_COPIES[1], "stage_root_nested_locations") == _function(
        _COPIES[0], "stage_root_nested_locations")


def test_control_the_core_rule_is_still_where_the_copies_are_compared_with():
    # A core refactor that moves the rule elsewhere should fail here with a clear reason, not compare the
    # copies with an unrelated function.
    text = ast.unparse(_tree(_CORE))
    assert "def deeper_holder(" in text and "candidate_locations(key)" in text
    assert "def held_by(" in text and "deeper_holder(location, nested_locations, object_key) is None" in text


def test_control_the_core_writes_the_field_the_copies_read():
    core = io.open(os.path.join(_REPO_ROOT, "backend", "backend", "common", "workflows",
                                "executionRecords.py"), encoding="utf-8").read()
    assert 'envelope["assetNestedLocations"]' in core
    for copy in _COPIES:
        assert '"assetNestedLocations"' in io.open(copy, encoding="utf-8").read(), copy
