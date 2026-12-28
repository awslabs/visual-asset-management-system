# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The CLI's next-step hints key on fragments of three of the bucket routes' fixed refusals: `bucket enable`
adds "run validate" when the 409 asks for a validation and "follow the run" when the 409 says a validation is
still running, `bucket delete` adds "disable first" when the 409 asks for a disable. The fragments live in
tools/VamsCLI/vamscli/constants.py, and the CLI tests' fake API copies the routes' texts in
tools/VamsCLI/tests/bucket_refusals.py. A reworded backend message would silently drop the hint and leave the
fake answering a text the API no longer sends; this test fails first.

The two modules are loaded from their files (neither is on the backend's import path), and nothing else of
the CLI is imported.
"""

import ast
import importlib.util
from pathlib import Path

import pytest

from backend.backend.handlers.buckets import bucketService as service

REPO_ROOT = Path(__file__).resolve().parents[4]
CLI_CONSTANTS = REPO_ROOT / "tools" / "VamsCLI" / "vamscli" / "constants.py"
CLI_FAKE_TEXTS = REPO_ROOT / "tools" / "VamsCLI" / "tests" / "bucket_refusals.py"


# Each hint fragment of the CLI and the backend message it keys on.
FRAGMENT_MESSAGES = {
    "BUCKET_NOT_VALIDATED_FRAGMENT": "MSG_NOT_VALIDATED",
    "BUCKET_ENABLE_VALIDATION_RUNNING_FRAGMENT": "MSG_ENABLE_VALIDATION_RUNNING",
    "BUCKET_DELETE_ACTIVE_FRAGMENT": "MSG_DELETE_ACTIVE",
}
# The 409s one `bucket enable` can answer; each enable hint must match its own message only.
ENABLE_CONFLICTS = ("MSG_NOT_VALIDATED", "MSG_ENABLE_VALIDATION_RUNNING", "MSG_VALIDATION_RUNNING")


def _string_constants(path: Path, names):
    """The values of the module-level string constants `names` of a Python file, read without running it."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    values = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id in names:
                values[node.targets[0].id] = ast.literal_eval(node.value)
    return values


def _load(path: Path):
    spec = importlib.util.spec_from_file_location(f"_cli_{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def fragments():
    if not CLI_CONSTANTS.is_file():
        pytest.skip(f"CLI constants not found at {CLI_CONSTANTS}")
    return _string_constants(CLI_CONSTANTS, set(FRAGMENT_MESSAGES))


@pytest.mark.unit
@pytest.mark.parametrize("fragment_name, message_name", sorted(FRAGMENT_MESSAGES.items()))
def test_each_cli_hint_fragment_is_in_its_backend_message(fragments, fragment_name, message_name):
    assert fragment_name in fragments, f"{fragment_name} is not a string constant of {CLI_CONSTANTS}"
    fragment = fragments[fragment_name]
    message = getattr(service, message_name)
    assert fragment and fragment == fragment.lower(), f"{fragment_name} is matched in lower case: {fragment!r}"
    assert fragment in message.lower(), (
        f"The CLI's hint fragment {fragment_name} ({fragment!r}) is not in the backend's {message_name} "
        f"({message!r}); reword the fragment with the message, or the CLI drops its next-step hint.")


@pytest.mark.unit
def test_the_cli_fake_answers_the_backends_texts():
    if not CLI_FAKE_TEXTS.is_file():
        pytest.skip(f"CLI test texts not found at {CLI_FAKE_TEXTS}")
    copies = _load(CLI_FAKE_TEXTS).BACKEND_MESSAGES
    assert copies, "The CLI test texts name no backend message"
    for name, text in copies.items():
        assert text == getattr(service, name), (
            f"tools/VamsCLI/tests/bucket_refusals.py {name} differs from the backend's message")


@pytest.mark.unit
@pytest.mark.parametrize("fragment_name", ["BUCKET_NOT_VALIDATED_FRAGMENT", "BUCKET_ENABLE_VALIDATION_RUNNING_FRAGMENT"])
def test_each_enable_hint_fragment_matches_only_its_own_message(fragments, fragment_name):
    fragment = fragments[fragment_name]
    matched = [name for name in ENABLE_CONFLICTS if fragment in getattr(service, name).lower()]
    assert matched == [FRAGMENT_MESSAGES[fragment_name]], (
        f"{fragment_name} ({fragment!r}) matches {matched}; an enable refusal would get the wrong hint")
