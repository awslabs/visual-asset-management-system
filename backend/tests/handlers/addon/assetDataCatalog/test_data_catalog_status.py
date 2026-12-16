# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The A1 ``catalogStatus`` (spec 7.6 table, first matching row wins), with the P7b marker window: a reprocess
marker counts only while it is live."""

import pytest

from backend.backend.handlers.addon.assetDataCatalog import dataCatalogState as st

pytestmark = pytest.mark.unit

NOW = 1_800_000_000
LIVE = st.iso_at(NOW - 60)
STALE = st.iso_at(NOW - st.REPROCESS_MARKER_TTL_SECONDS - 1)


@pytest.mark.parametrize("record, capability, expected", [
    (None, True, "notEnabled"),
    (None, False, "notEnabled"),
    ({"state": "deregistering"}, True, "deregistered"),
    ({"state": "deregistered"}, True, "deregistered"),
    ({"state": "enabled", "failureReason": "DataCatalogCommitFailed"}, True, "failed"),
    ({"state": "enabling"}, True, "building"),
    ({"state": "enabled", "openRuns": [{"runId": "r1", "startedAt": NOW - 60}]}, True, "building"),
    ({"state": "enabled", "pendingWholeAssetRunId": "r1"}, True, "building"),
    ({"state": "enabled", "pendingReprocessRunId": "r2", "pendingReprocessSince": LIVE}, True, "building"),
    ({"state": "enabled", "openRuns": []}, True, "ready"),
])
def test_one_case_per_row(record, capability, expected):
    assert st.catalog_status(record, capability, now_epoch=NOW) == expected


def test_precedence():
    assert st.catalog_status({"state": "deregistered", "failureReason": "DataCatalogCommitFailed"}, True,
                             now_epoch=NOW) == "deregistered"
    assert st.catalog_status({"state": "enabling", "failureReason": "DataCatalogCommitFailed"}, True,
                             now_epoch=NOW) == "failed"


def test_a_stale_or_untimed_reprocess_marker_is_ignored():
    # The P7b binding addendum (spec 6.5): a marker older than the window, or one without its time, is stale.
    assert st.catalog_status({"state": "enabled", "pendingReprocessRunId": "r2", "pendingReprocessSince": STALE},
                             True, now_epoch=NOW) == "ready"
    assert st.catalog_status({"state": "enabled", "pendingReprocessRunId": "r2"}, True, now_epoch=NOW) == "ready"


def test_the_record_a_commit_leaves_for_an_asset_with_no_catalogable_file_is_ready():
    # Review Focus 3: the commit writes enabled, no failureReason, an empty openRuns, and clears its markers.
    record = {"state": "enabled", "generation": 1, "openRuns": [], "schemaHash": "h", "schemaSource": "inferred",
              "lastCatalogExecutionId": "exec-1"}
    assert st.catalog_status(record, True, now_epoch=NOW) == "ready"


def test_ended_and_stale_open_runs_are_not_building():
    # Spec 6.9 as amended 2026-12-14: a failed run's entry stays (stamped endedAt) and is not a run still working;
    # an entry older than the claim TTL (an aborted or timed-out run) is not either.
    ended = {"state": "enabled", "openRuns": [{"runId": "r1", "startedAt": NOW - 60, "endedAt": NOW - 10}]}
    stale = {"state": "enabled", "openRuns": [{"runId": "r1", "startedAt": NOW - st.CLAIM_TTL_SECONDS - 1}]}
    untimed = {"state": "enabled", "openRuns": [{"runId": "r1"}]}
    for record in (ended, stale, untimed):
        assert st.catalog_status(record, True, now_epoch=NOW) == "ready"


# F14 (smoke D6, add-on off then on): the Glue database is new, the record's last commit is in the old one.
OLD, NEW = "2026-01-01T00:00:00Z", "2026-02-01T00:00:00Z"


@pytest.mark.parametrize("record, created, unreadable, expected", [
    ({"state": "enabled", "lastCatalogCompletedAt": OLD}, NEW, False, "building"),
    ({"state": "enabled", "lastCatalogCompletedAt": NEW}, NEW, False, "ready"),  # the healing run committed
    ({"state": "enabled", "lastCatalogCompletedAt": NEW}, OLD, False, "ready"),
    ({"state": "enabled"}, NEW, False, "ready"),  # no commit yet: no tables to lose
    ({"state": "enabled", "lastCatalogCompletedAt": OLD}, None, False, "ready"),  # not asked
    ({"state": "enabled", "lastCatalogCompletedAt": OLD}, None, True, "building"),  # asked and could not read
    ({"state": "enabled"}, None, True, "ready"),
    ({"state": "enabled", "lastCatalogCompletedAt": OLD, "failureReason": "DataCatalogCommitFailed"}, NEW, False,
     "failed"),
    ({"state": "deregistered", "lastCatalogCompletedAt": OLD}, NEW, False, "deregistered"),
])
def test_an_enabled_record_committed_before_the_glue_database_is_not_ready(record, created, unreadable, expected):
    assert st.catalog_status(record, True, now_epoch=NOW, database_created_at=created,
                             database_unreadable=unreadable) == expected
    assert st.derive_catalog_status(record, True, NOW, created, unreadable)[0] == expected


@pytest.mark.parametrize("record, expected", [
    # D13: a re-registration that started no run leaves its time instead of a commit
    ({"state": "enabled", "lastCatalogCompletedAt": OLD, "tablesRegisteredAt": NEW}, "ready"),
    ({"state": "enabled", "lastCatalogCompletedAt": OLD, "tablesRegisteredAt": OLD}, "building"),  # an older database's
    ({"state": "enabled", "lastCatalogCompletedAt": OLD}, "building"),                              # tables still missing
    ({"state": "enabling", "lastCatalogCompletedAt": OLD, "tablesRegisteredAt": NEW}, "building"),  # not finished
    ({"state": "enabled", "lastCatalogCompletedAt": NEW, "tablesRegisteredAt": OLD}, "ready"),
])
def test_a_re_registration_time_counts_like_a_commit_time(record, expected):
    assert st.catalog_status(record, True, now_epoch=NOW, database_created_at=NEW) == expected


@pytest.mark.parametrize("record, expected", [
    # D22: the pending run of an enabled record has ended without committing, so it is not a run still working.
    ({"state": "enabled", "pendingWholeAssetRunId": "r1",
      "openRuns": [{"runId": "r1", "startedAt": NOW - 600, "endedAt": NOW - 500}]}, "ready"),
    # A queued run (no entry yet), a running one, and another run's ended entry all still count.
    ({"state": "enabled", "pendingWholeAssetRunId": "r1"}, "building"),
    ({"state": "enabled", "pendingWholeAssetRunId": "r1", "openRuns": [{"runId": "r1", "startedAt": NOW - 60}]},
     "building"),
    ({"state": "enabled", "pendingWholeAssetRunId": "r1",
      "openRuns": [{"runId": "r2", "startedAt": NOW - 600, "endedAt": NOW - 500}]}, "building"),
])
def test_a_pending_run_that_has_ended_does_not_hold_the_asset_at_building(record, expected):
    assert st.catalog_status(record, True, now_epoch=NOW) == expected
