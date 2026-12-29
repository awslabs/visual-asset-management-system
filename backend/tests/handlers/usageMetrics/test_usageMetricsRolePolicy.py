# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Guard: a usage metrics function never calls a DynamoDB method its role lacks (#3103 L6-D1).

The allowed actions are read from the CDK builder source (`usageMetricsFunctions.ts`, `assetFunctions.ts`,
`databaseFunctions.ts`), so widening a grant there and the code stays in step. The calls are found by
parsing the handler and lifecycle code (`ast`), limited to the functions each Lambda runs."""

import ast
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
    return found


def _needed(calls):
    needed = set()
    for method in calls:
        needed |= _ACTIONS[method]
    return needed


@pytest.mark.unit
class TestUsageMetricsRolePolicy:
    def test_the_aggregator_calls_only_what_its_role_grants(self):
        granted = _builder_actions("usageMetricsFunctions.ts", "usageMetricsStorageTable.grant(")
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
