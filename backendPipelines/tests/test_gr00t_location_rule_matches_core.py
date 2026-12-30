# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""The GR00T launch function and container decide which keys a nested asset holds with the core location rule.

A pipeline function and container cannot import ``backend/``, so the GR00T launch function and container
repeat ``normalize_location``, ``_is_preview_of`` and ``contains`` from
``backend/backend/common/assetLocations.py``. This test compares each copy's code with the core function
(docstrings aside) and the preview marker with the core constant, so a change to the core rule that is not
made in this pipeline too fails here. ``nested_locations_of_root`` and ``held_by_nested``, which read the
manifest's ``assetNestedLocations`` and apply the rule to it, are the same as the Cosmos 3 copies.

Durable (root CLAUDE.md Rule 13): a copy can drift on any edit to the core rule or to the pipeline.
"""

import ast
import io
import os

import pytest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_CORE = os.path.join(_REPO_ROOT, "backend", "backend", "common", "assetLocations.py")
_CORE_PATTERNS = os.path.join(_REPO_ROOT, "backend", "backend", "common", "s3PathPatterns.py")
_CORE_ATTRIBUTION = os.path.join(_REPO_ROOT, "backend", "backend", "common", "fileAttribution.py")
_NVIDIA = os.path.join(_REPO_ROOT, "backendPipelines", "genAi", "nvidia")
_COSMOS3 = os.path.join(_NVIDIA, "cosmos", "3", "lambda", "vamsExecuteCosmos3Pipeline.py")
_COPIES = [
    os.path.join(_NVIDIA, "gr00t", "lambda", "vamsExecuteGr00tFinetunePipeline.py"),
    os.path.join(_NVIDIA, "gr00t", "containerN1.7", "__main__.py"),
]
_IDS = ["gr00t-lambda", "gr00t-container"]
_RULE = ["normalize_location", "_is_preview_of", "contains"]
_PIPELINE_ONLY = ["nested_locations_of_root", "held_by_nested"]
# The launch function reports the refusal as the task failure cause, which Step Functions holds to 256 characters.
_TASK_FAILURE_CAUSE_LIMIT = 256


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
def test_the_pipeline_copy_of_the_location_rule_is_the_core_rule(copy, name):
    assert _function(copy, name) == _function(_CORE, name)


@pytest.mark.parametrize("copy", _COPIES, ids=_IDS)
def test_the_preview_marker_is_the_core_marker(copy):
    assert _constant(copy, "PREVIEW_FILE_PATTERN") == _constant(_CORE_PATTERNS, "PREVIEW_FILE_PATTERN")


@pytest.mark.parametrize("copy", _COPIES, ids=_IDS)
@pytest.mark.parametrize("name", _PIPELINE_ONLY)
def test_the_manifest_reader_is_the_one_the_cosmos_3_copy_has(copy, name):
    assert _function(copy, name) == _function(_COSMOS3, name)


def test_control_the_core_still_reads_previews_and_folders_and_writes_the_field_the_copies_read():
    # A core refactor that moves the rule elsewhere should fail here with a clear reason, not compare the
    # copies with an unrelated function.
    assert "_is_preview_of(loc, object_key)" in ast.unparse(_tree(_CORE))
    core = io.open(os.path.join(_REPO_ROOT, "backend", "backend", "common", "workflows",
                                "executionRecords.py"), encoding="utf-8").read()
    assert 'envelope["assetNestedLocations"]' in core
    for copy in _COPIES:
        assert '"assetNestedLocations"' in io.open(copy, encoding="utf-8").read(), copy


def test_the_unknown_list_refusal_names_the_causes_and_the_core_bound():
    bound = f"{_constant(_CORE_ATTRIBUTION, 'MAX_MANIFEST_NESTED_LOCATIONS'):,}"
    for copy in _COPIES:
        message = _constant(copy, "NESTED_LOCATIONS_UNKNOWN")
        assert "assetLocationIndex" in message and "run again" in message and f"more than {bound}" in message
    assert len(_constant(_COPIES[0], "NESTED_LOCATIONS_UNKNOWN")) <= _TASK_FAILURE_CAUSE_LIMIT
