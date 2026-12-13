#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Carry-forward trap 1 (P10a round 2): a file whose extraction failed for good is not planned by every later run;
and two files with one source key never write the same part names (review M8)."""

import pytest

from sysdata_catalog_harness import load_local
from test_sysdata_catalog_plan import HASH, Lookup, build, document, pf, row, table

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def plan():
    return load_local("catalogPlan")


@pytest.fixture(scope="module")
def keys():
    return load_local("dataCatalogKeys")


def marker(keys, key, version="v1", reason="extractLimitExceeded", attempts=1, **extra):
    value = {"recordKey": keys.failed_record_key(key, version), "relativeFileKey": key, "versionId": version,
             "state": "failed", "failureReason": reason, "failedAttempts": attempts, "schemaHash": HASH}
    value.update(extra)
    return value


@pytest.mark.parametrize("reason", ["extractTimeout", "extractLimitExceeded", "schemaIncompatible",
                                    "fargateJobFailed"])
def test_a_final_failure_at_this_version_is_not_planned(plan, keys, reason):
    files = [pf(plan, "/bag/a.mcap"), pf(plan, "/bag/b.mcap")]
    result = build(plan, files, document(table("imu")), {"/bag/a.mcap": [marker(keys, "/bag/a.mcap", reason=reason)]})
    assert [i["relativeFileKey"] for i in result.items] == ["/bag/b.mcap"]
    assert result.counts["skippedPreviouslyFailed"] == 1
    assert {"relativeFileKey": "/bag/a.mcap", "reason": "previouslyFailed"} in result.skipped


def test_a_transient_failure_is_retried_until_the_attempt_cap(plan, keys):
    files = [pf(plan, "/bag/a.mcap")]
    for attempts, planned in ((1, True), (plan.FAILED_ATTEMPTS_MAX - 1, True), (plan.FAILED_ATTEMPTS_MAX, False)):
        rows = {"/bag/a.mcap": [marker(keys, "/bag/a.mcap", reason="extractError", attempts=attempts)]}
        result = build(plan, files, document(table("imu")), rows)
        assert bool(result.items) is planned, attempts


def test_a_changed_version_schema_or_a_reprocess_plans_it_again(plan, keys):
    doc = document(table("imu"))
    rows = {"/bag/a.mcap": [marker(keys, "/bag/a.mcap")]}
    assert build(plan, [pf(plan, "/bag/a.mcap", version="v2")], doc, rows).items
    other_schema = {"/bag/a.mcap": [marker(keys, "/bag/a.mcap", schemaHash="x" * 64)]}
    assert build(plan, [pf(plan, "/bag/a.mcap")], doc, other_schema).items
    assert build(plan, [pf(plan, "/bag/a.mcap")], doc, rows, reason="reprocess").items


def test_an_identical_re_upload_of_a_failed_file_is_not_planned(plan, keys):
    rows = {"/bag/a.mcap": [marker(keys, "/bag/a.mcap", contentIdentity="SHA256:same")]}
    lookup = Lookup(identity={("/bag/a.mcap", "v2"): "SHA256:same"})
    assert build(plan, [pf(plan, "/bag/a.mcap", version="v2")], document(table("imu")), rows, lookup=lookup).items == []
    changed = Lookup(identity={("/bag/a.mcap", "v2"): "SHA256:other"})
    assert build(plan, [pf(plan, "/bag/a.mcap", version="v2")], document(table("imu")), rows, lookup=changed).items


def test_the_marker_is_not_a_file_row(keys):
    assert keys.failed_record_key("/a.csv", "v1").startswith("FAILED#")
    assert load_local("catalogPlan").FAILED_RECORD_PREFIX == "FAILED#"


def test_two_files_with_one_source_key_never_share_part_names(plan, keys, monkeypatch):
    doc = document(table("imu"))
    files = [pf(plan, "/bag/a.mcap"), pf(plan, "/bag/b.mcap"), pf(plan, "/bag/c.mcap")]
    monkeypatch.setattr(plan.dataCatalogKeys, "source_key", lambda key: "0" * 12 if key != "/bag/c.mcap" else "c" * 12)
    result = build(plan, files, doc)
    assert [i["relativeFileKey"] for i in result.items] == ["/bag/a.mcap", "/bag/c.mcap"]
    assert {"relativeFileKey": "/bag/b.mcap", "reason": "partNameCollision"} in result.skipped
    # A catalogued file holds its source key: a new file that collides with it is left out.
    result = build(plan, [pf(plan, "/bag/b.mcap")], doc, {"/bag/a.mcap": [row(keys, "/bag/a.mcap", version="v0")]})
    assert result.items == []


def test_prepare_commit_builds_the_failed_markers(keys):
    commit = load_local("catalogCommit")
    items = [{"status": "failed", "reason": "extractTimeout", "relativeFileKey": "/a.csv", "versionId": "v1",
              "fileRow": {"contentIdentity": "SHA256:x"}},
             {"status": "failed", "reason": "extractError", "relativeFileKey": "/b.csv", "versionId": "v2"},
             {"status": "ok", "relativeFileKey": "/c.csv", "versionId": "v3"}]
    file_rows = {"/b.csv": [marker(keys, "/b.csv", version="v2", reason="extractError", attempts=2)]}
    rows = commit.failed_markers(items, file_rows, HASH, now_iso="2026-12-13T00:00:00Z")
    assert rows == [
        {"recordKey": keys.failed_record_key("/a.csv", "v1"), "relativeFileKey": "/a.csv", "versionId": "v1",
         "state": "failed", "failureReason": "extractTimeout", "failedAttempts": 1, "schemaHash": HASH,
         "contentIdentity": "SHA256:x", "failedAt": "2026-12-13T00:00:00Z"},
        {"recordKey": keys.failed_record_key("/b.csv", "v2"), "relativeFileKey": "/b.csv", "versionId": "v2",
         "state": "failed", "failureReason": "extractError", "failedAttempts": 3, "schemaHash": HASH,
         "contentIdentity": None, "failedAt": "2026-12-13T00:00:00Z"},
    ]
