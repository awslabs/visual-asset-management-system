#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Failed-file markers (carry-forward trap 1; P10a review rounds 2 and 3): a file that keeps failing is not planned
by every run, a failure the environment caused is never final on its own, markers go stale and expire, and an asset
holds a bounded number of them. Also review round 1 M8: two files with one source key never share part names."""

import pytest

from sysdata_catalog_harness import load_local
from test_sysdata_catalog_plan import HASH, Lookup, build, document, pf, row, table

pytestmark = pytest.mark.unit

NOW = 1_800_000_000


@pytest.fixture(scope="module")
def plan():
    return load_local("catalogPlan")


@pytest.fixture(scope="module")
def keys():
    return load_local("dataCatalogKeys")


@pytest.fixture(scope="module")
def failures():
    return load_local("catalogFailures")


def context(plan, version="ver-1", fingerprint="lim-1", now=NOW):
    return plan.FailureContext(now, version, fingerprint)


def marker(keys, key, version="v1", reason="schemaIncompatible", attempts=1, fresh_retries=0, **extra):
    value = {"recordKey": keys.failed_record_key(key, version), "relativeFileKey": key, "versionId": version,
             "state": "failed", "failureReason": reason, "failedAttempts": attempts,
             "freshRetryFailures": fresh_retries, "schemaHash": HASH, "extractorVersion": "ver-1",
             "limitsFingerprint": "lim-1", "expiresAt": NOW + 3600}
    value.update(extra)
    return value


def planned(plan, keys, rows, files=None, **kwargs):
    files = files or [pf(plan, "/bag/a.mcap")]
    result = build(plan, files, document(table("imu")), rows, failures=kwargs.pop("failures", context(plan)),
                   **kwargs)
    return [i["relativeFileKey"] for i in result.items], result


@pytest.mark.parametrize("reason", ["schemaIncompatible", "fileTooLargeForLambda", "fileTooLargeForExtractor"])
def test_data_and_limit_failures_are_final_at_once(plan, keys, reason):
    items, result = planned(plan, keys, {"/bag/a.mcap": [marker(keys, "/bag/a.mcap", reason=reason)]},
                            files=[pf(plan, "/bag/a.mcap"), pf(plan, "/bag/b.mcap")])
    assert items == ["/bag/b.mcap"]
    assert result.counts["skippedPreviouslyFailed"] == 1
    assert {"relativeFileKey": "/bag/a.mcap", "reason": "previouslyFailed"} in result.skipped


@pytest.mark.parametrize("reason", ["extractTimeout", "extractLimitExceeded", "fargateJobFailed"])
def test_a_resource_failure_is_final_only_after_a_fresh_retry_failed(plan, keys, reason):
    rows = lambda **kw: {"/bag/a.mcap": [marker(keys, "/bag/a.mcap", reason=reason, **kw)]}  # noqa: E731
    assert planned(plan, keys, rows(attempts=1))[0] == ["/bag/a.mcap"]          # first failure: retried
    assert planned(plan, keys, rows(attempts=2))[0] == ["/bag/a.mcap"]          # warm retry failed: retried
    assert planned(plan, keys, rows(attempts=2, fresh_retries=1))[0] == []      # a fresh retry failed: final
    assert planned(plan, keys, rows(attempts=plan.FAILED_ATTEMPTS_MAX))[0] == []  # the attempt cap


def test_a_transient_failure_is_retried_until_the_attempt_cap(plan, keys):
    for attempts, expected in ((1, True), (plan.FAILED_ATTEMPTS_MAX - 1, True), (plan.FAILED_ATTEMPTS_MAX, False)):
        rows = {"/bag/a.mcap": [marker(keys, "/bag/a.mcap", reason="extractError", attempts=attempts)]}
        assert bool(planned(plan, keys, rows)[0]) is expected, attempts


@pytest.mark.parametrize("change", ["expired", "code", "limits", "catalogued", "version", "schema", "reprocess"])
def test_a_stale_marker_plans_the_file_again(plan, keys, change):
    rows = {"/bag/a.mcap": [marker(keys, "/bag/a.mcap")]}
    files, kwargs = None, {}
    if change == "expired":
        rows["/bag/a.mcap"][0]["expiresAt"] = NOW
    elif change == "code":
        kwargs["failures"] = context(plan, version="ver-2")
    elif change == "limits":
        kwargs["failures"] = context(plan, fingerprint="lim-2")
    elif change == "catalogued":
        rows["/bag/a.mcap"].append(row(keys, "/bag/a.mcap", schemaHash="x" * 64))
    elif change == "version":
        files = [pf(plan, "/bag/a.mcap", version="v2")]
    elif change == "schema":
        rows["/bag/a.mcap"][0]["schemaHash"] = "x" * 64
    elif change == "reprocess":
        kwargs["reason"] = "reprocess"
    assert planned(plan, keys, rows, files=files, **kwargs)[0] == ["/bag/a.mcap"], change


def test_only_a_strong_identity_carries_a_failure_to_another_version(plan, keys):
    rows = {"/bag/a.mcap": [marker(keys, "/bag/a.mcap", contentIdentity="SHA256:same")]}
    files = [pf(plan, "/bag/a.mcap", version="v2")]
    same = Lookup(identity={("/bag/a.mcap", "v2"): "SHA256:same"})
    assert planned(plan, keys, rows, files=files, lookup=same)[0] == []
    changed = Lookup(identity={("/bag/a.mcap", "v2"): "SHA256:other"})
    assert planned(plan, keys, rows, files=files, lookup=changed)[0] == ["/bag/a.mcap"]
    crc = {"/bag/a.mcap": [marker(keys, "/bag/a.mcap", contentIdentity="CRC64NVME:same")]}
    forged = Lookup(identity={("/bag/a.mcap", "v2"): "CRC64NVME:same"})
    assert planned(plan, keys, crc, files=files, lookup=forged)[0] == ["/bag/a.mcap"]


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
    result = build(plan, [pf(plan, "/bag/b.mcap")], doc, {"/bag/a.mcap": [row(keys, "/bag/a.mcap", version="v0")]})
    assert result.items == []


# ---------------------------------------------------------------------------------------------------------------
# The commit's markers
# ---------------------------------------------------------------------------------------------------------------

def test_prepare_commit_builds_the_markers(keys, failures):
    commit = load_local("catalogCommit")
    items = [{"status": "failed", "reason": "extractTimeout", "relativeFileKey": "/a.csv", "versionId": "v1",
              "fileRow": {"contentIdentity": "SHA256:x"}, "freshInvocation": True},
             {"status": "failed", "reason": "extractError", "relativeFileKey": "/b.csv", "versionId": "v2",
              "freshInvocation": True},
             {"status": "skipped", "reason": "fileTooLargeForLambda", "relativeFileKey": "/c.csv", "versionId": "v3"},
             {"status": "skipped", "reason": "emptyFile", "relativeFileKey": "/d.csv", "versionId": "v4"},
             {"status": "ok", "relativeFileKey": "/e.csv", "versionId": "v5"}]
    file_rows = {"/b.csv": [marker(keys, "/b.csv", version="v2", reason="extractError", attempts=2,
                                   extractorVersion=failures.extractor_version(),
                                   limitsFingerprint=failures.limits_fingerprint())]}
    rows, overflow = commit.failed_markers(items, file_rows, HASH, now_iso="2026-12-13T00:00:00Z", now=NOW)
    assert overflow == {}
    by_key = {r["relativeFileKey"]: r for r in rows}
    assert sorted(by_key) == ["/a.csv", "/b.csv", "/c.csv"]
    a, b, c = by_key["/a.csv"], by_key["/b.csv"], by_key["/c.csv"]
    assert a["recordKey"] == keys.failed_record_key("/a.csv", "v1")
    assert (a["failureKind"], a["failedAttempts"], a["freshRetryFailures"]) == ("resource", 1, 0)
    assert a["contentIdentity"] == "SHA256:x"
    assert (b["failureKind"], b["failedAttempts"], b["freshRetryFailures"]) == ("transient", 3, 1)
    assert c["failureKind"] == "limit"
    for value in rows:
        assert value["expiresAt"] == NOW + failures.FAILED_MARKER_TTL_SECONDS == NOW + 7 * 24 * 3600
        assert value["extractorVersion"] == failures.extractor_version()
        assert value["limitsFingerprint"] == failures.limits_fingerprint()
        assert value["schemaHash"] == HASH and value["state"] == "failed"


def _fresh_prior(keys, failures, **extra):
    """A previous marker of /a.csv at v1 the plan would still trust (this code, these limits, not expired)."""
    value = dict(extractorVersion=failures.extractor_version(), limitsFingerprint=failures.limits_fingerprint())
    value.update(extra)
    return marker(keys, "/a.csv", **value)


def _again(commit, prior, reason, fresh, extra_rows=()):
    item = {"status": "failed", "reason": reason, "relativeFileKey": "/a.csv", "versionId": "v1",
            "freshInvocation": fresh}
    rows, _ = commit.failed_markers([item], {"/a.csv": [prior, *extra_rows]}, HASH, now_iso="t", now=NOW)
    return rows[0]


def test_a_fresh_prior_marker_carries_its_counters(keys, failures):
    commit = load_local("catalogCommit")
    prior = _fresh_prior(keys, failures, reason="extractError", attempts=2)
    value = _again(commit, prior, "extractError", fresh=False)
    assert (value["failedAttempts"], value["freshRetryFailures"]) == (3, 0)
    assert failures.is_final(value) is True


# Review round 3 M1: a stale previous marker never carries its counters into the new one.
STALE = {
    "other extractor code": {"extractorVersion": "other-code"},
    "other limits": {"limitsFingerprint": "other-limits"},
    "expired": {"expiresAt": NOW - 1},
    "no expiry": {"expiresAt": None},
    "other schema": {"schemaHash": "cd" * 32},
}


@pytest.mark.parametrize("change", list(STALE.values()), ids=list(STALE))
def test_a_stale_prior_transient_marker_restarts_the_attempts(keys, failures, change):
    commit = load_local("catalogCommit")
    prior = _fresh_prior(keys, failures, reason="extractError", attempts=2, **change)
    value = _again(commit, prior, "extractError", fresh=True)
    assert (value["failedAttempts"], value["freshRetryFailures"]) == (1, 0)
    assert failures.is_final(value) is False


@pytest.mark.parametrize("change", list(STALE.values()), ids=list(STALE))
def test_a_warm_resource_failure_after_an_upgrade_is_not_final(keys, failures, change):
    """The warm-container case: a resource marker that had gone final on the old code (one fresh-retry failure)
    fails again on a warm container of the new code; it must get its fresh retry first."""
    commit = load_local("catalogCommit")
    prior = _fresh_prior(keys, failures, reason="extractTimeout", attempts=2, fresh_retries=1, **change)
    value = _again(commit, prior, "extractTimeout", fresh=False)
    assert (value["failedAttempts"], value["freshRetryFailures"]) == (1, 0)
    assert failures.is_final(value) is False


def test_a_prior_marker_of_a_version_catalogued_since_restarts(keys, failures):
    commit = load_local("catalogCommit")
    prior = _fresh_prior(keys, failures, reason="extractError", attempts=2)
    catalogued = {"recordKey": "FILE#" + "a" * 40 + "#v1", "versionId": "v1", "state": "current"}
    value = _again(commit, prior, "extractError", fresh=False, extra_rows=[catalogued])
    assert value["failedAttempts"] == 1


def test_the_same_resource_failure_on_a_fresh_retry_becomes_final(keys, failures):
    commit = load_local("catalogCommit")
    prior = _fresh_prior(keys, failures, reason="extractTimeout", attempts=1)
    warm = _again(commit, prior, "extractTimeout", fresh=False)
    assert (warm["failedAttempts"], warm["freshRetryFailures"], failures.is_final(warm)) == (2, 0, False)
    cold = _again(commit, prior, "extractTimeout", fresh=True)
    assert (cold["failedAttempts"], cold["freshRetryFailures"], failures.is_final(cold)) == (2, 1, True)


def test_markers_per_asset_are_capped_and_the_rest_counted(keys, failures, monkeypatch):
    commit = load_local("catalogCommit")
    monkeypatch.setattr(commit.catalogFailures, "FAILED_MARKERS_MAX", 2)
    existing = {"/old.csv": [marker(keys, "/old.csv")]}
    items = [{"status": "failed", "reason": "extractError", "relativeFileKey": f"/f{i}.csv", "versionId": "v"}
             for i in range(3)]
    items.append({"status": "failed", "reason": "extractError", "relativeFileKey": "/old.csv", "versionId": "v1"})
    rows, overflow = commit.failed_markers(items, existing, HASH, now_iso="t", now=NOW)
    assert sorted(r["relativeFileKey"] for r in rows) == ["/f0.csv", "/old.csv"]  # updating a marker is not new
    assert overflow == {"extractError": 2}


def test_the_plan_reads_a_bounded_number_of_markers(monkeypatch):
    import boto3
    from moto import mock_aws
    from sysdata_catalog_aws import aws_environment, create_state_table
    from sysdata_catalog_harness import load_handler
    aws_environment(monkeypatch)
    with mock_aws():
        module = load_handler("resolveSchema", {"ASSET_AUXILIARY_BUCKET_NAME": "aux",
                                                "ASSET_STORAGE_TABLE_NAME": "asset-table",
                                                "ASSET_DATA_CATALOG_STATE_STORAGE_TABLE_NAME": "state-table"})
        states = create_state_table("state-table")
        module.state_table = states
        keys = load_local("dataCatalogKeys")
        for i in range(30):
            states.put_item(Item={"databaseId:assetId": "db1:a1", "recordKey": keys.failed_record_key(f"/f{i}", "v"),
                                  "relativeFileKey": f"/f{i}", "state": "failed"})
        monkeypatch.setattr(module.catalogFailures, "FAILED_MARKERS_MAX", 7)
        rows = module._file_rows("db1", "a1")
        assert sum(len(v) for v in rows.values()) == 7
        assert boto3  # the moto client stack is in use


def test_failure_kinds(failures):
    assert failures.failure_kind("schemaIncompatible") == "data"
    assert failures.failure_kind("fileTooLargeForExtractor") == "limit"
    assert failures.failure_kind("extractLimitExceeded") == "resource"
    assert failures.failure_kind("extractError") == "transient"
    assert failures.needs_marker({"status": "skipped", "reason": "extractLimitExceeded"})
    assert not failures.needs_marker({"status": "skipped", "reason": "emptyFile"})


def test_the_extractor_version_follows_the_code_and_the_limits_follow_the_settings(failures, monkeypatch):
    version = failures.extractor_version()
    assert len(version) == 12 and version == failures.extractor_version()
    a = failures.limits_fingerprint({"DATA_CATALOG_CATALOG_MAX_LAMBDA_EXTRACT_FILE_SIZE_MB": "2048"})
    b = failures.limits_fingerprint({"DATA_CATALOG_CATALOG_MAX_LAMBDA_EXTRACT_FILE_SIZE_MB": "4096"})
    c = failures.limits_fingerprint({"DATA_CATALOG_CATALOG_MAX_LAMBDA_EXTRACT_FILE_SIZE_MB": "2048",
                                     "DATA_CATALOG_CATALOG_USE_FARGATE_EXTRACTOR": "true"})
    assert len({a, b, c}) == 3
    monkeypatch.setattr(failures, "_VERSION", None)
    monkeypatch.setattr(failures, "EXTRACTOR_MODULES", ("catalogFailures.py",))
    assert failures.extractor_version() != version


def test_the_fresh_invocation_flag(monkeypatch):
    from sysdata_catalog_harness import load_handler
    module = load_handler("extractFile", {"ASSET_AUXILIARY_BUCKET_NAME": "aux"})
    monkeypatch.setattr(module, "run_item", lambda *a, **k: {"status": "ok"})
    assert module.lambda_handler({})["freshInvocation"] is True
    assert module.lambda_handler({})["freshInvocation"] is False
