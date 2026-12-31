# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The step each history entry names is one rule in three places (#1735): the API trims a registration's
history by it (`transition_steps`, common/bucketRegistrations.py: the entries that name no step go first),
and the web page and the CLI read the history line by it. The shared cases of
tests/fixtures/bucketHistoryLines.json hold each entry's step; this suite asserts the backend's, the web's
jest suite (web/src/features/buckets/bucketRegistrations.history.test.ts) the page's, so a change to one
rule fails until the others and the fixture follow."""

import json
from pathlib import Path

import pytest

from backend.backend.common import bucketRegistrations as registrations

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "bucketHistoryLines.json"
STEP_KINDS = {"created", "registration", "enabled", "adopted", "left", "returned", "rolledBack"}


def _cases():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]


@pytest.mark.unit
def test_the_cases_name_every_step_kind_and_one_step_per_entry():
    cases = _cases()
    assert len(cases) >= 10
    named = {step for case in cases for step in case["steps"] if step}
    assert named == STEP_KINDS
    for case in cases:
        assert len(case["steps"]) == len(case["row"].get("transitions") or []), case["name"]


@pytest.mark.unit
@pytest.mark.parametrize("case", _cases(), ids=lambda case: case["name"])
def test_each_entry_names_the_step_the_web_page_reads(case):
    assert registrations.transition_steps(case["row"].get("transitions") or []) == case["steps"]


@pytest.mark.unit
@pytest.mark.parametrize("case", [case for case in _cases() if any(case["steps"])], ids=lambda case: case["name"])
def test_a_trimmed_history_keeps_every_entry_that_names_a_step(case):
    # Filled up past the limit with later disables and re-enables (entries the line does not name), the trim
    # drops those first and keeps each named entry and its step.
    transitions = list(case["row"]["transitions"])
    filler = [{"at": "2027-03-01T00:00:01Z", "from": "runtime:disabled", "to": "runtime:active", "by": "admin"},
              {"at": "2027-03-01T00:00:00Z", "from": "runtime:active", "to": "runtime:disabled", "by": "admin"}]
    padded = filler * registrations.MAX_TRANSITIONS + transitions
    assert [step for step in registrations.transition_steps(padded) if step] == [s for s in case["steps"] if s]
    kept = registrations.trimmed_transitions(padded)
    assert len(kept) == registrations.MAX_TRANSITIONS
    named = [entry for entry, step in zip(transitions, case["steps"]) if step]
    assert [entry for entry in kept if entry in named] == named
    kept_steps = [step for step in registrations.transition_steps(kept) if step]
    assert kept_steps == [step for step in case["steps"] if step]
