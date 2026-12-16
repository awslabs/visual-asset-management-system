#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""``_Commit._asset_update``: what a commit writes to and removes from the asset record (D21 round 2, D22).

* A changing commit writes the failed-file overflow (``failedFilesUncounted``) and removes a stale one, as it did
  before D21; a no-change commit touches neither.
* ``DataCatalogRunFailed`` (the generic code of an unhandled error) is cleared by any commit, a no-change commit
  included; any other failure code stays on a no-change commit.
* A commit clears the pending whole-asset marker of its own run, and the marker of a run whose ``openRuns`` entry
  carries ``endedAt`` (D22); a marker of a queued or running run is never cleared.
"""

import types

import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_commit_run_world import RunWorld

pytestmark = pytest.mark.unit

GENERIC = "DataCatalogRunFailed"
PENDING = ("pendingWholeAssetRunId", "pendingWholeAssetReason", "pendingSince", "plannedAt")


class Plan:
    def __init__(self, overflow):
        self.failed_overflow = overflow


@pytest.fixture()
def update(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        module = RunWorld().module
        commit_class = module._Commit

        def call(record, no_change=False, overflow=None, reason=None, run_id="run-1", counts=None):
            stub = types.SimpleNamespace(swap_time=0, execution_id="exec-1", run_id=run_id,
                                         _pending_run_ended=commit_class._pending_run_ended)
            plan = None if no_change else Plan(overflow or {})
            return commit_class._asset_update(stub, record, 0, {}, counts or {}, reason, plan, no_change)
        yield call


def test_a_changing_commit_writes_the_overflow(update):
    updates, remove, _ = update({}, overflow={"tooBig": 7})
    assert updates["failedFilesUncounted"] == {"tooBig": 7} and "failedFilesUncounted" not in remove


def test_a_changing_commit_removes_a_stale_overflow(update):
    updates, remove, _ = update({"failedFilesUncounted": {"x": 1}})
    assert "failedFilesUncounted" in remove and "failedFilesUncounted" not in updates


def test_a_changing_commit_with_no_overflow_and_no_stale_value_touches_nothing(update):
    updates, remove, _ = update({})
    assert "failedFilesUncounted" not in updates and "failedFilesUncounted" not in remove


def test_a_no_change_commit_never_writes_or_removes_the_overflow(update):
    updates, remove, _ = update({"failedFilesUncounted": {"x": 1}, "failureReason": GENERIC}, no_change=True)
    assert "failedFilesUncounted" not in updates and "failedFilesUncounted" not in remove


@pytest.mark.parametrize("no_change", [False, True])
def test_any_commit_clears_the_generic_run_failure_code(update, no_change):
    _, remove, _ = update({"failureReason": GENERIC}, no_change=no_change)
    assert "failureReason" in remove


def test_a_changing_commit_clears_or_replaces_any_other_code(update):
    updates, remove, _ = update({"failureReason": "DataCatalogCommitFailed"})
    assert "failureReason" in remove
    updates, remove, _ = update({"failureReason": GENERIC}, reason="DataCatalogTableRegistrationFailed")
    assert updates["failureReason"] == "DataCatalogTableRegistrationFailed" and "failureReason" not in remove


def test_a_no_change_commit_keeps_any_other_code(update):
    updates, remove, _ = update({"failureReason": "DataCatalogTableRegistrationFailed"}, no_change=True)
    assert "failureReason" not in remove and "failureReason" not in updates


def test_a_commit_clears_the_marker_of_its_own_run(update):
    _, remove, conditions = update({"pendingWholeAssetRunId": "run-1"})
    assert set(PENDING) <= set(remove) and conditions["pendingWholeAssetRunId"] == "run-1"


def test_a_commit_clears_the_marker_of_a_run_that_ended_without_committing(update):
    record = {"pendingWholeAssetRunId": "run-0", "openRuns": [{"runId": "run-0", "startedAt": 1, "endedAt": 2}]}
    _, remove, conditions = update(record)
    assert set(PENDING) <= set(remove) and conditions["pendingWholeAssetRunId"] == "run-0"
    _, remove, _ = update(record, no_change=True)
    assert set(PENDING) <= set(remove)


@pytest.mark.parametrize("record", [
    {"pendingWholeAssetRunId": "run-0"},                                                       # queued: no entry yet
    {"pendingWholeAssetRunId": "run-0", "openRuns": [{"runId": "run-0", "startedAt": 1}]},      # still running
    {"pendingWholeAssetRunId": "run-0", "openRuns": [{"runId": "other", "startedAt": 1, "endedAt": 2}]},
], ids=["queued", "running", "another run ended"])
def test_a_commit_leaves_the_marker_of_a_queued_or_running_run(update, record):
    _, remove, conditions = update(record)
    assert not set(PENDING) & set(remove) and "pendingWholeAssetRunId" not in conditions
