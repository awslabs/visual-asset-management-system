# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Guard: the functions that only report usage events hold no grant on the usage metrics table (#3103).

The upload, workflow-run, download, bucket-sync (revive) and favorite roll-up code sends queue messages.
Its code must call no DynamoDB method on the usage metrics table, and the builders of the bucket sync and
the workflow launcher must grant the table nothing, so a later change that adds a table call there fails
here until it gets its own grant and its own guard (see `test_usageMetricsRolePolicy.py`)."""

import ast
import os

import pytest

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", ".."))
_BACKEND = os.path.join(_ROOT, "backend", "backend")
_LIB = os.path.join(_ROOT, "infra", "lib", "lambdaBuilder")

_DYNAMODB_METHODS = {
    "update_item", "delete_item", "put_item", "get_item", "batch_get_item", "query", "scan",
    "batch_write_item", "batch_writer", "transact_write_items", "transact_get_items",
}
# Modules whose every function only builds and sends queue messages.
_SEND_ONLY_MODULES = ["common/usageMetrics.py", "common/usageMetricsDownloads.py"]
# The lifecycle functions the bucket sync runs (the revive is queued, not applied there).
_REVIVE_SENDERS = {"revive_file_row", "buffer_revive", "flush_revives", "send_file_op", "file_op_body"}
# Builder functions that must hold no usage metrics table grant.
_SEND_ONLY_BUILDERS = [("indexingFunctions.ts", "buildSqsBucketSyncFunction"),
                       ("workflowFunctions.ts", "buildExecuteWorkflowV2Function")]
_TABLE_GRANTS = ("usageMetricsStorageTable", "grantUsageMetricsRead", "grantUsageMetricsFileRowWrite",
                 "grantUsageMetricsTableWriteScoped")


def _read(*parts):
    with open(os.path.join(*parts), encoding="utf-8") as handle:
        return handle.read()


def _dynamodb_calls(path, functions=None):
    found = []
    for node in ast.walk(ast.parse(_read(path))):
        if functions is not None and not (isinstance(node, ast.FunctionDef) and node.name in functions):
            continue
        if functions is None and not isinstance(node, ast.Module):
            continue
        for call in ast.walk(node):
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) \
                    and call.func.attr in _DYNAMODB_METHODS:
                found.append(f"{call.func.attr}@{call.lineno}")
    return found


@pytest.mark.unit
class TestUsageMetricsProducerPolicy:
    @pytest.mark.parametrize("module", _SEND_ONLY_MODULES)
    def test_the_event_modules_call_no_dynamodb_method(self, module):
        assert _dynamodb_calls(os.path.join(_BACKEND, module)) == []

    def test_the_revive_senders_call_no_dynamodb_method(self):
        path = os.path.join(_BACKEND, "common", "usageMetricsLifecycle.py")
        names = {n.name for n in ast.walk(ast.parse(_read(path))) if isinstance(n, ast.FunctionDef)}
        assert _REVIVE_SENDERS <= names, "a revive sender was renamed: update this guard"
        assert _dynamodb_calls(path, _REVIVE_SENDERS) == []

    @pytest.mark.parametrize("file_name,function", _SEND_ONLY_BUILDERS)
    def test_the_send_only_builders_grant_no_table_access(self, file_name, function):
        text = _read(_LIB, file_name)
        start = text.index(f"export function {function}")
        end = text.find("\nexport function", start + 1)
        body = text[start:end if end > 0 else len(text)]
        assert "grantUsageMetricsProducer(fun" in body
        assert not [g for g in _TABLE_GRANTS if g in body], f"{function} grants the usage metrics table"
