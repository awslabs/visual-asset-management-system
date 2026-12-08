# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""The Cosmos 3 and Cosmos Transfer control-path checks decide which keys a nested asset holds with the
core location rule.

A pipeline function and container cannot import ``backend/``, so the launch functions and the containers
repeat ``normalize_location``, ``_is_preview_of`` and ``contains`` from
``backend/backend/common/assetLocations.py``. This test compares each copy's code with the core function
(docstrings aside) and the preview marker with the core constant, so a change to the core rule that is not
made in these pipelines too fails here. ``nested_locations_of_root`` and ``held_by_nested``, which read the
manifest's ``assetNestedLocations`` and apply the rule to it, are the same in all four copies.

Durable (root CLAUDE.md Rule 13): a copy can drift on any edit to the core rule or to a pipeline.
"""

import ast
import io
import os

import pytest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_CORE = os.path.join(_REPO_ROOT, "backend", "backend", "common", "assetLocations.py")
_CORE_PATTERNS = os.path.join(_REPO_ROOT, "backend", "backend", "common", "s3PathPatterns.py")
_COSMOS = os.path.join(_REPO_ROOT, "backendPipelines", "genAi", "nvidia", "cosmos")
_COPIES = [
    os.path.join(_COSMOS, "3", "lambda", "vamsExecuteCosmos3Pipeline.py"),
    os.path.join(_COSMOS, "3", "container", "__main__.py"),
    os.path.join(_COSMOS, "transfer", "lambda", "vamsExecuteCosmosTransferPipeline.py"),
    os.path.join(_COSMOS, "transfer", "container", "__main__.py"),
]
_IDS = ["cosmos3-lambda", "cosmos3-container", "transfer-lambda", "transfer-container"]
_RULE = ["normalize_location", "_is_preview_of", "contains"]
_PIPELINE_ONLY = ["nested_locations_of_root", "held_by_nested"]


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


@pytest.mark.parametrize("copy", _COPIES[1:], ids=_IDS[1:])
@pytest.mark.parametrize("name", _PIPELINE_ONLY)
def test_the_manifest_reader_is_the_same_in_every_copy(copy, name):
    assert _function(copy, name) == _function(_COPIES[0], name)


def test_control_the_core_contains_still_reads_previews_and_folders():
    # A core refactor that moves the rule elsewhere should fail here with a clear reason, not compare the
    # copies with an unrelated function.
    text = ast.unparse(_tree(_CORE))
    assert "def contains(" in text and "_is_preview_of(loc, object_key)" in text


def test_control_the_core_writes_the_field_the_copies_read():
    core = io.open(os.path.join(_REPO_ROOT, "backend", "backend", "common", "workflows",
                                "executionRecords.py"), encoding="utf-8").read()
    assert 'envelope["assetNestedLocations"]' in core
    for copy in _COPIES:
        assert '"assetNestedLocations"' in io.open(copy, encoding="utf-8").read(), copy


_CORE_ATTRIBUTION = os.path.join(_REPO_ROOT, "backend", "backend", "common", "fileAttribution.py")
# The launch functions report the refusal as the task failure cause, which Step Functions holds to 256 characters.
_TASK_FAILURE_CAUSE_LIMIT = 256


@pytest.mark.parametrize("copy", [_COPIES[0], _COPIES[2], _COPIES[3]], ids=[_IDS[0], _IDS[2], _IDS[3]])
def test_the_unknown_list_refusal_names_the_causes_and_fits_the_task_failure_cause(copy):
    message = _constant(copy, "NESTED_LOCATIONS_UNKNOWN")
    bound = f"{_constant(_CORE_ATTRIBUTION, 'MAX_MANIFEST_NESTED_LOCATIONS'):,}"
    assert "assetLocationIndex" in message and "run again" in message and f"more than {bound}" in message
    assert len(message) <= _TASK_FAILURE_CAUSE_LIMIT


def test_the_cosmos3_container_refusal_names_the_core_bound():
    bound = f"{_constant(_CORE_ATTRIBUTION, 'MAX_MANIFEST_NESTED_LOCATIONS'):,}"
    text = io.open(_COPIES[1], encoding="utf-8").read()
    assert "assetLocationIndex migration step" in text and f"more than {bound} are stored there" in text
