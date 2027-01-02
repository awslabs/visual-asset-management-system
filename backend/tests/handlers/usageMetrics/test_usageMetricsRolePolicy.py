# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Guard: a usage metrics function never calls a DynamoDB method its role lacks (#3103 L6-D1).

The allowed actions are read from the CDK builder source (`usageMetricsFunctions.ts`, `assetFunctions.ts`,
`databaseFunctions.ts`), so widening a grant there and the code stays in step. The calls are found by
parsing the handler and lifecycle code (`ast`), limited to the functions each Lambda runs."""

import ast
import fnmatch
import os
import re

import pytest

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", ".."))
_BACKEND = os.path.join(_ROOT, "backend", "backend")
_LIB = os.path.join(_ROOT, "infra", "lib", "lambdaBuilder")

# DynamoDB client or resource method -> the IAM action it needs. `transact_write_items` is authorized by
# the Put, Update and Delete it contains, so it maps to none of its own.
_ACTIONS = {
    "update_item": {"dynamodb:UpdateItem"},
    "delete_item": {"dynamodb:DeleteItem"},
    "put_item": {"dynamodb:PutItem"},
    "get_item": {"dynamodb:GetItem"},
    "batch_get_item": {"dynamodb:BatchGetItem"},
    "query": {"dynamodb:Query"},
    "scan": {"dynamodb:Scan"},
    "batch_write_item": {"dynamodb:BatchWriteItem"},
    "batch_writer": {"dynamodb:BatchWriteItem"},
}
# A transaction item names its action; it needs the same IAM action as the single call.
_TRANSACT = {"Put": {"dynamodb:PutItem"}, "Update": {"dynamodb:UpdateItem"}, "Delete": {"dynamodb:DeleteItem"}}


def _read(*parts):
    with open(os.path.join(*parts), encoding="utf-8") as handle:
        return handle.read()


def _builder_actions(file_name, anchor):
    """The `dynamodb:*` strings in the first grant after `anchor` in a builder file."""
    text = _read(_LIB, file_name)
    start = text.index(anchor)
    block = text[start:start + 700]
    end = block.find(");")
    return set(re.findall(r'"(dynamodb:\w+)"', block[:end if end > 0 else len(block)]))


def _calls(path, functions=None):
    """DynamoDB methods called in the named functions of a module (all functions when None), with the
    function that calls them."""
    tree = ast.parse(_read(path))
    found = {}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if functions is not None and node.name not in functions:
            continue
        for call in ast.walk(node):
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr in _ACTIONS:
                # `batch.delete_item(...)` on a batch writer is sent as BatchWriteItem (batch_writer covers it)
                if isinstance(call.func.value, ast.Name) and call.func.value.id == "batch":
                    continue
                found.setdefault(call.func.attr, set()).add(node.name)
            if isinstance(call, ast.Dict):
                for key in call.keys:
                    if isinstance(key, ast.Constant) and key.value in _TRANSACT:
                        found.setdefault(f"transact:{key.value}", set()).add(node.name)
    return found


def _needed(calls):
    needed = set()
    for method in calls:
        needed |= _TRANSACT[method.split(":")[1]] if method.startswith("transact:") else _ACTIONS[method]
    return needed


def _scoped_grant(file_name, anchor):
    """(actions, LeadingKeys pattern) of the first `grantUsageMetricsTableWriteScoped(...)` after `anchor`
    in a builder file, or of the function that `anchor` names."""
    text = _read(_LIB, file_name)
    text = text[text.index(anchor):]
    match = re.search(r'grantUsageMetricsTableWriteScoped\(\s*fun,\s*storageResources,\s*\[(.*?)\],\s*"([^"]+)"',
                      text, re.DOTALL)
    assert match, f"no scoped grant after {anchor}"
    return set(re.findall(r'"(dynamodb:\w+)"', match.group(1))), match.group(2)


def _function_body(file_name, name):
    text = _read(_LIB, file_name)
    start = text.index(f"export function {name}")
    end = text.find("\nexport function", start + 1)
    return text[start:end if end > 0 else len(text)]


@pytest.mark.unit
class TestUsageMetricsRolePolicy:
    def test_the_aggregator_calls_only_what_its_role_grants(self):
        granted = _builder_actions(
            "usageMetricsFunctions.ts",
            'grantUsageMetricsTable(\n        fun,\n        storageResources,\n        "dynamodb:UpdateItem"',
        )
        assert granted == {"dynamodb:UpdateItem", "dynamodb:Query", "dynamodb:BatchWriteItem"}
        calls = _calls(os.path.join(_BACKEND, "handlers", "usageMetrics", "usageMetricsAggregator.py"))
        lifecycle = _calls(os.path.join(_BACKEND, "common", "usageMetricsLifecycle.py"),
                           {"apply_revive", "apply_prefix_page", "_flag_row"})
        merged = {**calls, **lifecycle}
        missing = _needed(merged) - granted
        assert not missing, f"the aggregator calls {sorted(missing)} without a grant: {merged}"

    def test_the_revive_clears_a_marker_without_deleting(self):
        calls = _calls(os.path.join(_BACKEND, "common", "usageMetricsLifecycle.py"), {"apply_revive"})
        assert "delete_item" not in calls and "update_item" in calls

    def test_the_read_service_never_writes(self):
        granted = _builder_actions("usageMetricsFunctions.ts", "export function grantUsageMetricsRead")
        assert granted == {"dynamodb:GetItem", "dynamodb:BatchGetItem", "dynamodb:Query"}
        calls = _calls(os.path.join(_BACKEND, "handlers", "usageMetrics", "usageMetricsService.py"))
        calls = {m: f for m, f in calls.items() if m not in ("get_item", "query", "batch_get_item")}
        # the asset table read in the service uses the asset role (grantReadData); only writes matter here
        assert not calls, f"the read service calls a write method: {calls}"


# The code the asset files Lambda runs for each file lifecycle hook (move and rename re-key, archive,
# unarchive, permanent delete, and the folder-wide forms of the last three that share `sweep_prefix`).
_LIFECYCLE = os.path.join(_BACKEND, "common", "usageMetricsLifecycle.py")
_HOOKS = {
    "move_rename": {"rekey_file_rows", "_move_row_once"},
    "archive_file": {"set_archived", "_flag_row"},
    "unarchive_file": {"set_archived", "_flag_row"},
    "permanent_delete_file": {"delete_file_rows"},
    "folder_archive_unarchive_delete": {"sweep_prefix", "apply_prefix_page", "_flag_row"},
}
# Python modules that read or write the usage metrics table (or call a function that does). A module not
# listed here fails `test_no_unlisted_module_touches_the_usage_table`: add it with its own guard. Modules
# of the later slices are listed so the list does not change when they are merged in.
_TABLE_MODULES = {
    "handlers/assets/assetFiles.py", "handlers/databases/createDatabase.py",
    "handlers/databases/databaseService.py", "handlers/usageMetrics/usageMetricsAggregator.py",
    "handlers/usageMetrics/usageMetricsService.py", "handlers/usageMetrics/favoritesService.py",
    "handlers/usageMetrics/favoritesCleanup.py", "handlers/indexing/sqsBucketSync.py",
    "common/usageMetricsLifecycle.py", "common/usageMetricsRead.py", "common/favorites.py",
    "common/favoritesCleanup.py", "common/resourceNames.py",
    # Search usage (#3103, slice 4): one batched read of a counter row per indexed document.
    "common/usageMetricsIndex.py",
    # Natural-language search usage (#3103): BatchGetItem of counter rows by usageMetricsRead.batch_get_rows
    # for the vector search Lambda, guarded by test_the_natural_language_search_reads_with_only_the_grant_it_holds.
    "common/searchUsage.py",
}
_TABLE_MARKERS = re.compile(
    r"\b(metrics_table|metrics_table_name|USAGE_METRICS_STORAGE_TABLE|rekey_file_rows|delete_file_rows|"
    r"set_archived|sweep_prefix|apply_prefix_page|apply_revive|reset_database_row|batch_get_rows)\b")


@pytest.mark.unit
class TestFileLifecycleHookRolePolicy:
    def _granted(self):
        body = _function_body("assetFunctions.ts", "buildAssetFiles")
        assert "grantUsageMetricsFileRowWrite(fun, storageResources)" in body
        assert "grantUsageMetricsRead(fun, storageResources)" in body
        read = _builder_actions("usageMetricsFunctions.ts", "export function grantUsageMetricsRead")
        write, pattern = _scoped_grant("usageMetricsFunctions.ts", "export function grantUsageMetricsFileRowWrite")
        return read, write, pattern

    @pytest.mark.parametrize("hook", sorted(_HOOKS))
    def test_each_hook_calls_only_what_the_asset_files_role_grants(self, hook):
        read, write, _ = self._granted()
        calls = _calls(_LIFECYCLE, _HOOKS[hook])
        assert calls, f"{hook}: no DynamoDB call found (the function names changed?)"
        missing = _needed(calls) - read - write
        assert not missing, f"{hook} calls {sorted(missing)} without a grant: {calls}"

    def test_the_hooks_write_file_rows_only(self):
        _, write, pattern = self._granted()
        assert pattern == "A#*"
        # every key the hooks write is built by `file_key` or from the asset's `A#` partition key
        from common.usageMetrics import file_key
        assert fnmatch.fnmatchcase(file_key("db", "asset", "/a/b.txt")[0], pattern)
        tree = ast.parse(_read(_LIFECYCLE))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name in {n for names in _HOOKS.values() for n in names}:
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Name) and sub.id == "database_key":
                        raise AssertionError(f"{node.name} builds a database key; the role is scoped to {pattern}")
                    if isinstance(sub, ast.JoinedStr):
                        head = sub.values[0]
                        if isinstance(head, ast.Constant) and re.match(r"^[A-Z]#", str(head.value)):
                            assert fnmatch.fnmatchcase(str(head.value) + "x", pattern), (node.name, head.value)

    def test_the_hooks_write_with_the_actions_that_are_scoped(self):
        _, write, _ = self._granted()
        writes = {a for a in _needed(_calls(_LIFECYCLE, set().union(*_HOOKS.values())))
                  if a not in ("dynamodb:GetItem", "dynamodb:Query", "dynamodb:BatchGetItem")}
        assert writes <= write, f"a write action of the hooks is outside the scoped grant: {sorted(writes - write)}"

    def test_the_database_reset_calls_only_what_the_create_role_grants(self):
        actions, pattern = _scoped_grant("databaseFunctions.ts", "export function buildCreateDatabaseLambdaFunction")
        assert pattern == "D#*"
        calls = _calls(_LIFECYCLE, {"reset_database_row"})
        assert _needed(calls) and _needed(calls) <= actions, (calls, actions)
        tree = ast.parse(_read(_LIFECYCLE))
        function = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "reset_database_row")
        keys = [n.values[0].value for n in ast.walk(function)
                if isinstance(n, ast.JoinedStr) and isinstance(n.values[0], ast.Constant)
                and re.match(r"^[A-Z]#", str(n.values[0].value))]
        assert keys and all(fnmatch.fnmatchcase(k + "x", pattern) for k in keys), keys

    def test_the_indexers_read_counters_with_only_the_grant_they_hold(self):
        """The asset and file indexers read the counter row through usageMetricsIndex (BatchGetItem only) and
        their builders give them exactly that action (#3103, slice 4)."""
        body = _function_body("osSemanticSearchFunctions.ts", "grantIndexerUsageMetricsRead")
        assert set(re.findall(r'"(dynamodb:\w+)"', body)) == {"dynamodb:BatchGetItem"}, body
        for builder in ("buildAssetIndexingFunction", "buildFileIndexingFunction"):
            assert "grantIndexerUsageMetricsRead(fun, storageResources, config)" in _function_body(
                "osSemanticSearchFunctions.ts", builder)
        # usageMetricsIndex reads only through usageMetricsRead.batch_get_rows, which sends BatchGetItem.
        assert "batch_get_rows" in _read(os.path.join(_BACKEND, "common", "usageMetricsIndex.py"))
        calls = _calls(os.path.join(_BACKEND, "common", "usageMetricsRead.py"), {"batch_get_rows"})
        assert _needed(calls) == {"dynamodb:BatchGetItem"}, calls

    def test_the_natural_language_search_reads_with_only_the_grant_it_holds(self):
        """POST /search/nlp reads counter rows (BatchGetItem through usageMetricsRead) and the caller's
        favorites (Query and BatchGetItem); its builder grants exactly those and nothing that writes."""
        body = _function_body("osVectorSearchFunctions.ts", "buildVectorSearchFunction")
        assert "usageMetricsTableArn(storageResources)" in body
        assert 'actions: ["dynamodb:BatchGetItem"]' in body
        assert 'actions: ["dynamodb:Query", "dynamodb:BatchGetItem"]' in body
        for write in ("PutItem", "UpdateItem", "DeleteItem", "BatchWriteItem"):
            assert write not in body, write
        calls = _calls(os.path.join(_BACKEND, "common", "usageMetricsRead.py"), {"batch_get_rows"})
        assert _needed(calls) == {"dynamodb:BatchGetItem"}, calls

    def test_no_unlisted_module_touches_the_usage_table(self):
        found = set()
        for root, _dirs, files in os.walk(_BACKEND):
            for name in files:
                if not name.endswith(".py"):
                    continue
                path = os.path.join(root, name)
                relative = os.path.relpath(path, _BACKEND).replace(os.sep, "/")
                if _TABLE_MARKERS.search(_read(path)):
                    found.add(relative)
        unlisted = found - _TABLE_MODULES
        assert not unlisted, f"a module reaches the usage metrics table without a guard in this file: {sorted(unlisted)}"
