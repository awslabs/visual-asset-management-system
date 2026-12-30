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


_TABLES = {"favorites": "userFavoritesStorageTable", "usage": "usageMetricsStorageTable", "asset": "assetStorageTable"}
_READ_DATA = {"GetItem", "BatchGetItem", "Query", "Scan", "ConditionCheckItem", "DescribeTable"}
_FUNCTION_BODY_END = "\nexport function"


def _granted(function_name):
    """Per table, the `dynamodb:` actions the builder function grants on it: `<table>.grant(fun, ...)` lists,
    `grantFavoritesTable(fun, storageResources, ...)` lists (the favorites table, granted by name so the storage
    stack exports no table ARN), `grantReadData` (the read actions) and the shared usage metrics read helper."""
    text = _read(_BUILDER)
    start = text.index(f"export function {function_name}")
    end = text.find(_FUNCTION_BODY_END, start + 1)
    body = text[start:end if end > 0 else len(text)]
    granted = {name: set() for name in _TABLES}
    for name, attribute in _TABLES.items():
        for match in re.finditer(rf"dynamo\.{attribute}\.grant\((.*?)\);", body, re.DOTALL):
            granted[name] |= {a.split(":")[1] for a in re.findall(r'"(dynamodb:\w+)"', match.group(1))}
        if re.search(rf"dynamo\.{attribute}\.grantReadData\(", body):
            granted[name] |= _READ_DATA
    for match in re.finditer(r"grantFavoritesTable\(\s*fun,\s*storageResources,(.*?)\);", body, re.DOTALL):
        granted["favorites"] |= {a.split(":")[1] for a in re.findall(r'"(dynamodb:\w+)"', match.group(1))}
    for match in re.finditer(r"grantUsageMetricsTable\(\s*fun,\s*storageResources,(.*?)\);", body, re.DOTALL):
        granted["usage"] |= {a.split(":")[1] for a in re.findall(r'"(dynamodb:\w+)"', match.group(1))}
    if "grantUsageMetricsRead(fun" in body:
        granted["usage"] |= {"GetItem", "BatchGetItem", "Query"}
    return granted


def test_the_favorites_table_helper_grants_exactly_the_listed_actions_on_the_table_and_its_indexes():
    # The guard above counts `grantFavoritesTable(...)` lists as grants on the favorites table, so the helper
    # must grant those actions, on that table's ARN and index ARN only.
    text = _read(_BUILDER)
    start = text.index("export function grantFavoritesTable(")
    body = text[start:text.find(_FUNCTION_BODY_END, start + 1)]
    assert "userFavoritesStorageTable.tableName" in body
    assert "actions: actions," in body
    assert "resources: [tableArn, `${tableArn}/index/*`]" in body
    assert ":table/${name}`" in body


def test_the_usage_metrics_table_helper_grants_exactly_the_listed_actions_on_the_table_arn_by_name():
    # `grantUsageMetricsTable(...)` lists count as grants on the usage metrics table (granted by name so the
    # storage stack exports no table ARN), so the helper must grant those actions on that table's ARN only.
    text = _read(os.path.join(os.path.dirname(_BUILDER), "usageMetricsFunctions.ts"))
    start = text.index("export function grantUsageMetricsTable(")
    body = text[start:text.find(_FUNCTION_BODY_END, start + 1)]
    assert "actions," in body and "resources: [usageMetricsTableArn(storageResources)]" in body
    arn = text[text.index("export function usageMetricsTableArn("):start]
    assert "usageMetricsStorageTable.tableName" in arn and ":table/${" in arn
    assert ".tableArn" not in text.replace("`usageMetricsStorageTable.tableArn`", "")


def _classify(text, default):
    """The table a piece of code names: by the name of the helper or variable that yields it."""
    lowered = text.lower()
    if "favorites_table" in lowered:
        return "favorites"
    if "metrics_table" in lowered:
        return "usage"
    if "asset_table" in lowered:
        return "asset"
    return default


def _needed(*paths, default=None):
    """Per table, the actions the code in `paths` needs. `path::name,name` limits a path to those functions;
    `path@usage` names the table a path's unlabelled `table_name()` means. A call whose table cannot be
    named fails the test (the guard must not guess)."""
    needed = {name: set() for name in _TABLES}
    for entry in paths:
        path, _, names = entry.partition("::")
        path, _, path_default = path.partition("@")
        tree = ast.parse(_read(os.path.join(_BACKEND, path)))
        module_calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
        if names:
            wanted = set(names.split(","))
            functions = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name in wanted]
        else:
            functions = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]
        for function in functions:
            # `name = <expr>`: the table a local variable stands for
            variables = {}
            for node in ast.walk(function):
                if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                    variables[node.targets[0].id] = _classify(ast.unparse(node.value), None)
            parameters = [a.arg for a in function.args.args]

            def table_of(expression):
                text = ast.unparse(expression)
                found = _classify(text, None)
                if found:
                    return [found]
                if isinstance(expression, ast.Name):
                    if variables.get(expression.id):
                        return [variables[expression.id]]
                    if expression.id in parameters:  # the caller names it: read every call site
                        index = parameters.index(expression.id)
                        sites = [c for c in module_calls
                                 if isinstance(c.func, ast.Name) and c.func.id == function.name and len(c.args) > index]
                        return [t for c in sites for t in table_of_site(c.args[index])]
                return [path_default] if path_default else []

            def table_of_site(expression):
                found = _classify(ast.unparse(expression), None)
                return [found] if found else []

            for node in ast.walk(function):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _METHODS:
                    if isinstance(node.func.value, ast.Name) and node.func.value.id == "batch":
                        continue  # a batch writer's delete is sent as BatchWriteItem
                    receiver = node.func.value
                    tables = table_of(receiver)
                    if not tables:  # `client.batch_get_item(RequestItems={name: ...})`: the table is in the arguments
                        # `RequestItems={name: {...}}`: the table names are the dictionary's keys
                        tables = [t for a in node.keywords
                                  for e in (a.value.keys if isinstance(a.value, ast.Dict) else [a.value])
                                  for t in table_of(e)]
                    assert tables, f"{path}:{node.lineno} {function.name}: no table found for {ast.unparse(node)[:80]}"
                    for table in tables:
                        needed[table].add(_METHODS[node.func.attr])
                if isinstance(node, ast.Dict):
                    for key, value in zip(node.keys, node.values):
                        if isinstance(key, ast.Constant) and key.value in _TRANSACT and isinstance(value, ast.Dict):
                            for inner_key, inner in zip(value.keys, value.values):
                                if isinstance(inner_key, ast.Constant) and inner_key.value == "TableName":
                                    tables = table_of(inner)
                                    assert tables, f"{path}:{node.lineno} {function.name}: transaction without a table"
                                    for table in tables:
                                        needed[table].add(_TRANSACT[key.value])
    return needed


def _check(needed, granted, label):
    for table in _TABLES:
        missing = needed[table] - granted[table]
        assert not missing, f"{label}: calls {sorted(missing)} on the {table} table without a grant (granted {sorted(granted[table])})"


@pytest.mark.unit
class TestFavoritesRolePolicy:
    def test_the_favorites_service_calls_only_what_its_role_grants(self):
        needed = _needed("common/favorites.py", "handlers/usageMetrics/favoritesService.py",
                         "common/usageMetricsRead.py@usage::batch_get_rows,asset_metrics_for")
        assert needed["favorites"] and needed["usage"] and needed["asset"], needed
        _check(needed, _granted("buildFavoritesServiceFunction"), "favorites service")

    def test_the_cleanup_consumer_calls_only_what_its_role_grants(self):
        needed = _needed("common/favoritesCleanup.py", "handlers/usageMetrics/favoritesCleanup.py",
                         "common/favorites.py::remove_favorite,build_remove_transaction,_decrement,_transact")
        assert needed["favorites"] and needed["usage"] and needed["asset"], needed
        _check(needed, _granted("buildFavoritesCleanupFunction"), "favorites cleanup consumer")

    def test_a_grant_on_one_table_does_not_cover_a_call_on_another(self):
        # The old check compared one union per function. DeleteItem on the usage table must not excuse a
        # DeleteItem on the favorites table, and the reverse.
        needed = {"favorites": {"DeleteItem"}, "usage": set(), "asset": set()}
        granted = {"favorites": {"Query"}, "usage": {"DeleteItem"}, "asset": set()}
        with pytest.raises(AssertionError):
            _check(needed, granted, "union would pass this")


class TestAssetListUsageRolePolicy:
    def test_the_asset_list_reads_the_counter_rows_with_batch_get_item_only(self):
        text = _read(_BUILDER)
        start = text.index("export function grantAssetListUsage(")
        body = text[start:text.find(_FUNCTION_BODY_END, start + 1)]
        statements = re.findall(r"actions: \[(.*?)\],\s*resources: \[(.*?)\]", body, re.DOTALL)
        usage = [set(re.findall(r'"dynamodb:(\w+)"', a)) for a, r in statements if "usageMetricsStorageTable" in r]
        usage += [set(re.findall(r'"dynamodb:(\w+)"', a))
                  for a in re.findall(r"grantUsageMetricsTable\(\s*fun,\s*storageResources,(.*?)\);", body, re.DOTALL)]
        assert usage == [{"BatchGetItem"}], statements
        # the code it runs reads counter rows only through usageMetricsRead.batch_get_rows (BatchGetItem)
        needed = _needed("common/usageMetricsRead.py@usage::batch_get_rows")
        assert needed["usage"] == {"BatchGetItem"}, needed
        source = _read(os.path.join(_BACKEND, "common", "assetListUsage.py"))
        assert "metrics_table()" not in source and "usageMetricsStorage" not in source
