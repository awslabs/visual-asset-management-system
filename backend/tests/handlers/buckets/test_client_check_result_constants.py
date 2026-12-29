# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The web page and the CLI read a validation run's check results by the values the API answers (#1735): the
four results (`pass`, `fail`, `warn`, `notRun`) and the fixed reason a server from before `notRun` gave a check
that did not run, which both clients still read as not run. Each client holds its own copy of these values
(web/src/features/buckets/constants.ts, tools/VamsCLI/vamscli/constants.py), so a changed backend value would
make a client count a check as failed, or miss a failure; this test fails first.

The two files are read as text (neither is on the backend's import path); nothing of the clients runs."""

import ast
import re
from pathlib import Path

import pytest

from backend.backend.common import runtimeBucketEvents as events
from backend.backend.handlers.buckets import bucketValidation as validation

REPO_ROOT = Path(__file__).resolve().parents[4]
WEB_CONSTANTS = REPO_ROOT / "web" / "src" / "features" / "buckets" / "constants.ts"
CLI_CONSTANTS = REPO_ROOT / "tools" / "VamsCLI" / "vamscli" / "constants.py"

# Each client constant and the backend value it stands for.
WEB = {
    "CHECK_RESULT_PASS": events.CHECK_PASS,
    "CHECK_RESULT_FAIL": events.CHECK_FAIL,
    "CHECK_RESULT_WARN": events.CHECK_WARN,
    "CHECK_RESULT_NOT_RUN": events.CHECK_NOT_RUN,
    "CHECK_NOT_RUN_REASON": validation.NOT_RUN,
}
CLI = {
    "BUCKET_CHECK_PASS": events.CHECK_PASS,
    "BUCKET_CHECK_FAIL": events.CHECK_FAIL,
    "BUCKET_CHECK_WARN": events.CHECK_WARN,
    "BUCKET_CHECK_NOT_RUN": events.CHECK_NOT_RUN,
    "BUCKET_CHECK_NOT_RUN_REASON": validation.NOT_RUN,
}


def _web_constants(names):
    text = WEB_CONSTANTS.read_text(encoding="utf-8")
    values = {}
    for name in names:
        found = re.findall(rf'^export const {name} = "([^"\\]*)";$', text, flags=re.MULTILINE)
        if len(found) == 1:
            values[name] = found[0]
    return values


def _cli_constants(names):
    tree = ast.parse(CLI_CONSTANTS.read_text(encoding="utf-8"))
    values = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id in names:
                values[node.targets[0].id] = ast.literal_eval(node.value)
    return values


@pytest.mark.unit
def test_the_backend_answers_four_results_and_one_not_run_reason():
    assert {events.CHECK_PASS, events.CHECK_FAIL, events.CHECK_WARN, events.CHECK_NOT_RUN} == {
        "pass", "fail", "warn", "notRun"}
    assert validation.NOT_RUN_RESULT == events.CHECK_NOT_RUN


@pytest.mark.unit
@pytest.mark.parametrize("path, read, expected", [
    (WEB_CONSTANTS, _web_constants, WEB),
    (CLI_CONSTANTS, _cli_constants, CLI),
], ids=["web", "cli"])
def test_each_client_reads_the_values_the_api_answers(path, read, expected):
    if not path.is_file():
        pytest.skip(f"client constants not found at {path}")
    values = read(set(expected))
    assert set(values) == set(expected), f"{path} lacks {sorted(set(expected) - set(values))} as one string constant"
    for name, value in expected.items():
        assert values[name] == value, f"{path} {name} is {values[name]!r}; the API answers {value!r}"
