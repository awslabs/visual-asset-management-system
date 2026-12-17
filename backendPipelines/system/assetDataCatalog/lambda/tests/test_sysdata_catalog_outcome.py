#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The outcome a run records in its state."""

import pytest

from sysdata_catalog_harness import load_local

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def outcome():
    return load_local("catalogOutcome")


def test_a_long_cause_is_cut(outcome):
    failure = outcome.recorded_failure("DataCatalogFolderConflict", "x" * 5000)
    assert failure == {"status": "failed", "error": "DataCatalogFolderConflict", "cause": "x" * 1024}


def test_a_short_cause_is_kept(outcome):
    assert outcome.recorded_failure("E", "short")["cause"] == "short"


def test_is_recorded_failure_only_for_a_failed_outcome(outcome):
    assert outcome.is_recorded_failure({"outcome": outcome.recorded_failure("E", "c")}) is True
    assert outcome.is_recorded_failure({"outcome": outcome.recorded_skip("bucketNotConnected")}) is False
    assert outcome.is_recorded_failure({"outcome": {"status": "committed"}}) is False
    assert outcome.is_recorded_failure({"outcome": "failed"}) is False
    assert outcome.is_recorded_failure({}) is False
    assert outcome.is_recorded_failure(None) is False


def test_a_recorded_skip(outcome):
    skip = outcome.recorded_skip("bucketNotConnected")
    assert skip == {"status": "skipped", "reason": "bucketNotConnected"}
    assert outcome.is_recorded_skip({"outcome": skip}) is True
    assert outcome.is_recorded_skip({"outcome": outcome.recorded_failure("E", "c")}) is False
    assert outcome.is_recorded_skip({}) is False
