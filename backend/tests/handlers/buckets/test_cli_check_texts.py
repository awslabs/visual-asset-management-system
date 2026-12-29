# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The CLI says what a bucket needs to pass each validation check (`BUCKET_CHECK_TO_PASS` in
tools/VamsCLI/vamscli/constants.py, printed as "To pass: ..." under a failed or warned check), and the web
report's information control says the same (`CHECK_HELP` in web/src/features/buckets/constants.ts). A check
added to the validation function (its `CHECK_*` ids, `run` included) or to the validate route (`start`)
without a text in both would be printed and shown without one; this test fails first. It also holds each
CLI text to the web's, so the two never drift apart.

The CLI constants are read without running them (neither the CLI nor the web is on the backend's import
path), and the web constants are read as text.
"""

import ast
import re
from pathlib import Path

import pytest

from backend.backend.handlers.buckets import bucketService as service
from backend.backend.handlers.buckets import bucketValidation as validation

REPO_ROOT = Path(__file__).resolve().parents[4]
CLI_CONSTANTS = REPO_ROOT / "tools" / "VamsCLI" / "vamscli" / "constants.py"
WEB_CONSTANTS = REPO_ROOT / "web" / "src" / "features" / "buckets" / "constants.ts"


def _backend_check_ids():
    """Every check id the API answers: the validation function's CHECK_* constants and the route's `start`."""
    ids = [value for name, value in vars(validation).items()
           if name.startswith("CHECK_") and isinstance(value, str) and name not in ("CHECK_ORDER",)]
    ids.append(service.VALIDATION_NOT_STARTED_CHECK["check"])
    return sorted(set(ids))


def _cli_to_pass():
    tree = ast.parse(CLI_CONSTANTS.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) \
                and node.targets[0].id == "BUCKET_CHECK_TO_PASS":
            return ast.literal_eval(node.value)
    return None


def _web_to_pass():
    """`{check id: toPass}` of the web's CHECK_HELP (one `id: { checks: "...", toPass: "..." }` entry per id)."""
    text = WEB_CONSTANTS.read_text(encoding="utf-8")
    start = text.index("export const CHECK_HELP")
    block = text[start:text.index("\n};\n", start)]
    entries = re.findall(r'\n    (\w+): \{\n        checks: "((?:[^"\\]|\\.)*)",\n        toPass: "((?:[^"\\]|\\.)*)",'
                         r'\n    \}', block)
    return {check: to_pass.replace('\\"', '"') for check, _checks, to_pass in entries}


@pytest.fixture(scope="module")
def cli_texts():
    if not CLI_CONSTANTS.is_file():
        pytest.skip(f"CLI constants not found at {CLI_CONSTANTS}")
    texts = _cli_to_pass()
    assert texts, f"BUCKET_CHECK_TO_PASS is not a dict constant of {CLI_CONSTANTS}"
    return texts


@pytest.mark.unit
def test_the_backend_ids_are_read():
    ids = _backend_check_ids()
    assert set(validation.CHECK_ORDER) <= set(ids)
    assert {"run", "start"} <= set(ids)


@pytest.mark.unit
@pytest.mark.parametrize("check_id", _backend_check_ids())
def test_every_check_has_a_cli_to_pass_text(cli_texts, check_id):
    text = cli_texts.get(check_id)
    assert text and text.endswith("."), (
        f"The check {check_id!r} has no BUCKET_CHECK_TO_PASS text in {CLI_CONSTANTS}; add one (and the web's "
        f"CHECK_HELP entry), or the CLI prints a failure of it with no next step.")


@pytest.mark.unit
def test_the_cli_names_no_check_the_backend_does_not_define(cli_texts):
    assert sorted(cli_texts) == _backend_check_ids()


@pytest.mark.unit
def test_each_cli_text_is_the_webs(cli_texts):
    if not WEB_CONSTANTS.is_file():
        pytest.skip(f"Web constants not found at {WEB_CONSTANTS}")
    web = _web_to_pass()
    assert sorted(web) == _backend_check_ids(), "The web's CHECK_HELP does not have one entry per check id"
    for check_id, text in cli_texts.items():
        assert text == web[check_id], f"The CLI's and the web's To pass text of {check_id!r} differ"
