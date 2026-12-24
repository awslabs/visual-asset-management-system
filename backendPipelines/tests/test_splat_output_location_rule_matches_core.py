# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""The Splat Toolbox container finds each splat output's viewer data with the core key rules.

The container writes a camera file into the viewer data of each splat file it outputs before the workflow's
output step lands that file in the asset, so it works out the file's key itself. It cannot import
``backend/``, so ``container/vams_utils/output_locations.py`` repeats the rules the output step, the upload
handler and the auxiliary preview stream apply. This test compares each copy's code with the core function
(docstrings aside) and each constant with the core constant, so a change to a core rule that is not made in
the container too fails here; the control tests fail when the core stops composing the key from them.
"""

import ast
import io
import os

import pytest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_CORE = os.path.join(_REPO_ROOT, "backend", "backend")
_LOCATIONS = os.path.join(_CORE, "common", "assetLocations.py")
_EXTENSION = os.path.join(_CORE, "common", "workflows", "outputPathExtension.py")
_RECORDS = os.path.join(_CORE, "common", "workflows", "executionRecords.py")
_PATTERNS = os.path.join(_CORE, "common", "s3PathPatterns.py")
_OUTPUT_STEP = os.path.join(_CORE, "handlers", "workflows", "sfn", "processWorkflowExecutionOutput.py")
_STREAM = os.path.join(_CORE, "handlers", "assets", "streamAuxiliaryPreviewAsset.py")
_COPY = os.path.join(_REPO_ROOT, "backendPipelines", "3dRecon", "splatToolbox", "container", "vams_utils",
                     "output_locations.py")

_RULES = [
    (_EXTENSION, "normalize_output_path_extension"),
    (_EXTENSION, "apply_output_path_extension"),
    (_LOCATIONS, "normalize_location"),
    (_LOCATIONS, "_file_name"),
    (_LOCATIONS, "_is_preview_of"),
    (_LOCATIONS, "_preview_splits"),
    (_LOCATIONS, "object_key_for_path"),
    (_RECORDS, "aux_preview_file_prefix"),
]
_CONSTANTS = [
    (_PATTERNS, "PREVIEW_FILE_PATTERN"),
    (_EXTENSION, "NO_EXTENSION"),
    (_RECORDS, "_AUXILIARY_PREVIEW_PREFIX"),
]


def _tree(path):
    return ast.parse(io.open(path, encoding="utf-8").read())


def _function_node(path, name):
    found = [n for n in _tree(path).body if isinstance(n, ast.FunctionDef) and n.name == name]
    assert len(found) == 1, f"{name} not defined once at the top of {path}"
    return found[0]


def _function(path, name):
    node = _function_node(path, name)
    body = node.body[1:] if node.body and isinstance(node.body[0], ast.Expr) and isinstance(
        getattr(node.body[0], "value", None), ast.Constant) else node.body
    return ast.dump(ast.Module(body=body, type_ignores=[])), ast.dump(node.args)


def _constant(path, name):
    for node in _tree(path).body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == name for t in node.targets):
            return ast.literal_eval(node.value)
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == name:
            return ast.literal_eval(node.value)
    raise AssertionError(f"{name} is not assigned at the top of {path}")


def _source(path, name):
    return ast.unparse(_function_node(path, name))


@pytest.mark.parametrize("core,name", _RULES, ids=[name for _, name in _RULES])
def test_the_container_copy_of_each_rule_is_the_core_rule(core, name):
    assert _function(_COPY, name) == _function(core, name)


@pytest.mark.parametrize("core,name", _CONSTANTS, ids=[name for _, name in _CONSTANTS])
def test_each_constant_is_the_core_constant(core, name):
    assert _constant(_COPY, name) == _constant(core, name)


def test_control_the_output_step_lands_an_output_by_these_rules():
    # The output step inserts the extension before the file name and sends the path with a leading '/',
    # which the upload handler (and _destination_key) reads as a path in the asset. A refactor that changes
    # how the key is composed fails here with a reason, rather than leaving the container's copy unchecked.
    assert "ope.apply_output_path_extension(relative, extension)" in _source(
        _OUTPUT_STEP, "_output_file_path")
    assert "er.normalize_file_key(relative_key)" in _source(_OUTPUT_STEP, "_completion_request_key")
    assert "object_key_for_request(base, er.normalize_file_key(relative))" in _source(
        _OUTPUT_STEP, "_destination_key")
    request = _source(_LOCATIONS, "object_key_for_request")
    assert "object_key_for_path(loc, raw)" in request and "'..' in raw.split('/')" in request


def test_control_the_stream_route_reads_a_full_key_under_the_database():
    # The viewer asks for '{file key}/preview/cameras.json'; for a folder location the route reads a full key
    # as '{databaseId}/{key}', the layout aux_preview_file_prefix writes.
    assert "aux_key = f'{db}/{stripped}'" in _source(_STREAM, "resolve_aux_preview_key")
