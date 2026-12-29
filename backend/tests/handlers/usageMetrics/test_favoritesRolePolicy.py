# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Guard: the favorites functions never call a DynamoDB method their role lacks (#3103 L6-D1).

The granted actions are read from `favoritesFunctions.ts` (all `dynamodb:` strings of each builder
function); the calls are found by parsing the code each Lambda runs. Transaction items name their
action (`Put`, `Update`, `Delete`) and count as the same IAM action."""

import ast
import os
import re

import pytest

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", ".."))
_BACKEND = os.path.join(_ROOT, "backend", "backend")
_BUILDER = os.path.join(_ROOT, "infra", "lib", "lambdaBuilder", "favoritesFunctions.ts")

_METHODS = {
    "update_item": "UpdateItem", "delete_item": "DeleteItem", "put_item": "PutItem", "get_item": "GetItem",
    "batch_get_item": "BatchGetItem", "query": "Query", "scan": "Scan", "batch_write_item": "BatchWriteItem",
    "batch_writer": "BatchWriteItem",
}
_TRANSACT = {"Put": "PutItem", "Update": "UpdateItem", "Delete": "DeleteItem"}


def _read(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def _granted(function_name):
    """Every `dynamodb:` action in the builder function's body."""
    text = _read(_BUILDER)
    start = text.index(f"export function {function_name}")
    end = text.find("\nexport function", start + 1)
    return {a.split(":")[1] for a in re.findall(r'"(dynamodb:\w+)"', text[start:end if end > 0 else len(text)])}


def _needed(*paths, only=None):
    """Actions the code in `paths` needs; `only` limits a path (as `path::name,name`) to those functions."""
    needed = set()
    for entry in paths:
        path, _, names = entry.partition("::")
        tree = ast.parse(_read(os.path.join(_BACKEND, path)))
        if names:
            wanted = set(names.split(","))
            tree = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name in wanted]
        else:
            tree = [tree]
        for node in (n for root in tree for n in ast.walk(root)):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _METHODS:
                if isinstance(node.func.value, ast.Name) and node.func.value.id == "batch":
                    continue  # a batch writer's delete is sent as BatchWriteItem
                needed.add(_METHODS[node.func.attr])
            if isinstance(node, ast.Dict):
                for key in node.keys:
                    if isinstance(key, ast.Constant) and key.value in _TRANSACT:
                        needed.add(_TRANSACT[key.value])
    return needed


@pytest.mark.unit
class TestFavoritesRolePolicy:
    def test_the_favorites_service_calls_only_what_its_role_grants(self):
        needed = _needed("common/favorites.py", "handlers/usageMetrics/favoritesService.py")
        assert needed and needed <= _granted("buildFavoritesServiceFunction"), needed - _granted(
            "buildFavoritesServiceFunction")

    def test_the_cleanup_consumer_calls_only_what_its_role_grants(self):
        needed = _needed("common/favoritesCleanup.py", "handlers/usageMetrics/favoritesCleanup.py",
                         "common/favorites.py::remove_favorite,build_remove_transaction,_decrement,_transact")
        assert needed and needed <= _granted("buildFavoritesCleanupFunction"), needed - _granted(
            "buildFavoritesCleanupFunction")
