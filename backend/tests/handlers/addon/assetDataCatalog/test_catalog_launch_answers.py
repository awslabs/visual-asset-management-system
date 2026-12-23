# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The catalog launcher's list of pre-start refusals stays tied to the execute handler.

The launcher drops an answer as "rejected" only when executeWorkflow gives it before start_execution. These
tests pin each listed text to executeWorkflow.py (as test_zip_launch_answers.py pins the zip service's list),
so a reworded refusal there fails here until the list is updated on purpose, and an answer the handler can
also give after a start is never listed.
"""

import ast
import os

import pytest

from backend.backend.handlers.addon.assetDataCatalog import catalogLaunch as cl
from common.workflows import executionLocks as el
from common.workflows import systemPipelines as sp

pytestmark = pytest.mark.unit

_BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "..", "backend"))
EXECUTE_WORKFLOW = os.path.join(_BACKEND, "handlers", "workflows", "executeWorkflow.py")


@pytest.fixture(scope="module")
def tree():
    with open(EXECUTE_WORKFLOW, encoding="utf-8") as f:
        return ast.parse(f.read())


def _function(tree, name):
    return next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name)


def _string_constants(node):
    return {n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)}


def _early_return_messages(tree, *function_names):
    found = set()
    for name in function_names:
        for ret in (n for n in ast.walk(_function(tree, name)) if isinstance(n, ast.Return)):
            for d in (n for n in ast.walk(ret) if isinstance(n, ast.Dict)):
                for key, value in zip(d.keys, d.values):
                    if isinstance(key, ast.Constant) and key.value == "message" \
                            and isinstance(value, ast.Constant) and isinstance(value.value, str):
                        found.add(value.value)
    return found


def test_every_listed_pre_start_text_is_an_early_return_of_the_execute_handler(tree):
    early = _early_return_messages(tree, "execute_workflow", "_resolve_and_authorize_pipelines",
                                   "_resolve_and_authorize_assets")
    shared = {sp.SYSTEM_EXECUTION_INVALID_MESSAGE, el.LOCK_CONFLICT_MESSAGE, *el.LOCK_CONFLICT_MESSAGE_BY_SCOPE.values()}
    missing = {m for m in cl.PRE_START_REFUSAL_MESSAGES if m not in early and m not in shared}
    assert not missing, f"no longer an early return of execute_workflow: {missing}"


def test_no_listed_pre_start_text_is_also_an_answer_of_the_exception_mapping(tree):
    """lambda_handler's exception arms can follow a started run: none of their texts may be read as 'no run
    exists'."""
    mapped = _string_constants(_function(tree, "lambda_handler"))
    assert not (cl.PRE_START_REFUSAL_MESSAGES & mapped)


def test_the_validation_envelopes_are_early_returns(tree):
    texts = _string_constants(_function(tree, "execute_workflow"))
    for envelope in cl.PRE_START_REFUSAL_ENVELOPES:
        assert envelope in texts


def test_the_list_holds_the_zip_service_list():
    """The catalog list is the zip service's plus the early refusals a catalog launch can meet."""
    from backend.tests.handlers.zipDownloads import zipHarness
    zipDownloadService = zipHarness.load_handlers().svc
    assert zipDownloadService.PRE_START_REFUSAL_MESSAGES <= cl.PRE_START_REFUSAL_MESSAGES
    assert cl.PRE_START_REFUSAL_MESSAGES - zipDownloadService.PRE_START_REFUSAL_MESSAGES == {
        "A referenced pipeline uses the DeadlineCloud execution type, which is not enabled for this deployment.",
        "The output asset bucket is invalid."}
    assert cl.PRE_START_REFUSAL_ENVELOPES == zipDownloadService.PRE_START_REFUSAL_ENVELOPES
