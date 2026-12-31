# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Static contracts of the workflow execution queue: every lock release frees the slot too, the queue code
names no capability, add-on or pipeline, and the configuration reads safely."""

import io
import pathlib
import re
import sys
import tokenize

import pytest

from backend.backend.common.workflows import executionQueue as eq

BACKEND = pathlib.Path(__file__).resolve().parents[3] / "backend"
QUEUE_FILES = [BACKEND / "common/workflows/executionQueue.py",
               BACKEND / "handlers/workflows/executionQueuePromoter.py"]


def _py_files():
    return [p for p in BACKEND.rglob("*.py") if "/tests/" not in str(p)]


def _code_only(text):
    """The source with comments and string literals (docstrings included) removed, so a mention in prose neither
    counts as a call nor pays for a missing one."""
    out = []
    for token in tokenize.generate_tokens(io.StringIO(text).readline):
        if token.type in (tokenize.COMMENT, tokenize.STRING):
            continue
        if sys.version_info >= (3, 12) and token.type in (
                getattr(tokenize, "FSTRING_START", -1), getattr(tokenize, "FSTRING_MIDDLE", -1),
                getattr(tokenize, "FSTRING_END", -1)):
            continue
        out.append(token.string)
    return " ".join(out)


TERMINAL_LOCK_RELEASE = re.compile(r"\brelease_locks_for_execution\s*\(")
LAUNCH_LOCK_RELEASE = re.compile(r"\brelease_locks\s*\(")
SLOT_RELEASE = re.compile(r"\b(release_slot_if_enabled|release_slot|_release_slot_best_effort|_finish_run)\s*\(")


@pytest.mark.unit
def test_every_terminal_lock_release_site_also_releases_the_queue_slot():
    """A file that releases an execution's locks also frees its queue slot, at least once per terminal release.

    Matched on code only (comments and strings removed) and on the bare call name, so an import alias
    (`from ...executionLocks import release_locks_for_execution as free`) or a module alias is still a call it
    sees by its definition below, and a docstring mention pays for nothing. A file that releases locks from
    memory (`release_locks(`, a failed launch) must free a slot somewhere too. The lock module itself defines
    the functions and is exempt."""
    exempt = {"executionLocks.py"}
    missing = []
    for path in _py_files():
        if path.name in exempt:
            continue
        code = _code_only(path.read_text())
        aliases = re.findall(r"import\s+release_locks_for_execution\s+as\s+(\w+)", code.replace(" ", " "))
        sites = len(TERMINAL_LOCK_RELEASE.findall(code)) + sum(
            len(re.findall(rf"\b{alias}\s*\(", code)) for alias in aliases)
        launch_sites = len(LAUNCH_LOCK_RELEASE.findall(code))
        slots = len(SLOT_RELEASE.findall(code))
        if slots < sites or (launch_sites and not slots):
            missing.append(f"{path.relative_to(BACKEND)}: {sites} terminal and {launch_sites} launch lock "
                           f"release(s), {slots} slot release(s)")
    # systemWorkflowLauncher only reads the locks table; it never releases.
    assert missing == [], missing


@pytest.mark.unit
def test_the_parity_check_sees_an_alias_and_ignores_prose():
    aliased = ("from common.workflows.executionLocks import release_locks_for_execution as free\n"
               "def end(x):\n    free(x)\n")
    code = _code_only(aliased)
    assert re.findall(r"import\s+release_locks_for_execution\s+as\s+(\w+)", code) == ["free"]
    prose = 'def f():\n    """release_slot_if_enabled( is mentioned here"""\n    # release_slot_if_enabled(\n'
    assert not SLOT_RELEASE.findall(_code_only(prose))


@pytest.mark.unit
def test_queue_code_names_no_pipeline_capability_or_addon():
    banned = re.compile(r"catalog|genai|miris|vntana|veerum|preview|zipArchive|metadataExtraction|"
                        r"pointCloud|splat|isaac", re.IGNORECASE)
    hits = []
    for path in QUEUE_FILES:
        for number, line in enumerate(path.read_text().splitlines(), 1):
            if banned.search(line):
                hits.append(f"{path.name}:{number}: {line.strip()}")
    assert hits == []


@pytest.mark.unit
class TestConfigFromEnv:
    def test_disabled_unless_the_string_true(self, monkeypatch):
        monkeypatch.delenv(eq.ENV_ENABLED, raising=False)
        assert eq.config_from_env().enabled is False
        monkeypatch.setenv(eq.ENV_ENABLED, "1")
        assert eq.config_from_env().enabled is False
        monkeypatch.setenv(eq.ENV_ENABLED, "True")
        assert eq.config_from_env().enabled is True

    def test_zero_cap_is_unlimited_and_bad_values_fall_back(self, monkeypatch):
        monkeypatch.setenv(eq.ENV_MAX_IN_FLIGHT, "0")
        monkeypatch.setenv(eq.ENV_SYSTEM_MAX_IN_FLIGHT, "abc")
        monkeypatch.setenv(eq.ENV_FAIRNESS, "bogus")
        cfg = eq.config_from_env()
        assert cfg.cap_for(eq.LANE_USER) is None
        assert cfg.cap_for(eq.LANE_SYSTEM) == eq.DEFAULT_SYSTEM_MAX_IN_FLIGHT
        assert cfg.fairness == eq.FAIRNESS_PER_ASSET

    def test_release_helper_is_a_no_op_when_disabled(self, monkeypatch):
        monkeypatch.setenv(eq.ENV_ENABLED, "false")
        assert eq.release_slot_if_enabled(object(), "E1") is False


@pytest.mark.unit
class TestFairnessGroup:
    def test_per_asset_uses_the_first_input_asset(self):
        assert eq.fairness_group(eq.FAIRNESS_PER_ASSET, "db:wf", {"databaseId": "d", "assetId": "a"}) == "d:a"

    def test_per_asset_without_inputs_falls_back_to_the_workflow(self):
        assert eq.fairness_group(eq.FAIRNESS_PER_ASSET, "db:wf", None) == "db:wf"

    def test_per_workflow_and_none(self):
        assert eq.fairness_group(eq.FAIRNESS_PER_WORKFLOW, "db:wf", {"assetId": "a"}) == "db:wf"
        assert eq.fairness_group(eq.FAIRNESS_NONE, "db:wf", {"assetId": "a"}) == "all"
