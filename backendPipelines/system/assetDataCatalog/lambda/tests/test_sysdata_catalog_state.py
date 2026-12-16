#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The conditional writes of the catalog-state ASSET record (moto DynamoDB)."""

import os
import re
import threading
import time

import pytest
from boto3.dynamodb.conditions import Key
from moto import mock_aws

from sysdata_catalog_aws import CATALOGED_ASSETS_BY_DATABASE_INDEX, aws_environment, create_state_table
from sysdata_catalog_harness import REPO_ROOT, load_local

pytestmark = pytest.mark.unit

NOW = "2027-01-02T03:04:05Z"


@pytest.fixture()
def state(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        yield load_local("catalogState"), create_state_table()


def entry(n):
    return {"runId": f"r{n}", "runKey": f"k{n}", "executionId": f"e{n}", "startedAt": int(time.time()) - 60 + n}


def put_asset(table, **attributes):
    item = {"databaseId:assetId": "db1:a1", "recordKey": "ASSET", "databaseId": "db1", "assetId": "a1",
            "generation": 3}
    item.update(attributes)
    table.put_item(Item=item)


def test_create_enabling_record(state):
    module, table = state
    assert module.create_enabling_record(table, "db1", "a1", NOW) is True
    item = module.get_asset_record(table, "db1", "a1")
    keys = load_local("dataCatalogKeys")
    assert item["state"] == "enabling" and item["generation"] == 0
    assert item["databaseId"] == "db1" and item["assetId"] == "a1"
    assert item["dbKey"] == keys.db_key("db1") and item["assetKey"] == keys.asset_key("db1", "a1")
    assert item["catalogedDatabaseId"] == "db1" and item["allListPartition"] == "assetCatalog"
    assert item["dateModified"] == NOW
    assert module.create_enabling_record(table, "db1", "a1", "2030-01-01T00:00:00Z") is False
    assert module.get_asset_record(table, "db1", "a1")["dateModified"] == NOW


def test_enabling_record_is_in_the_database_scope_index(state):
    module, table = state
    module.create_enabling_record(table, "db1", "a1", NOW)
    items = table.query(IndexName=CATALOGED_ASSETS_BY_DATABASE_INDEX,
                        KeyConditionExpression=Key("catalogedDatabaseId").eq("db1"))["Items"]
    assert len(items) == 1 and items[0]["assetId"] == "a1"
    assert table.query(IndexName=CATALOGED_ASSETS_BY_DATABASE_INDEX,
                       KeyConditionExpression=Key("catalogedDatabaseId").eq("db2"))["Items"] == []


def test_append_open_run_returns_the_generation(state):
    module, table = state
    put_asset(table, openRuns=[entry(n) for n in range(19)])
    assert module.append_open_run(table, "db1", "a1", entry(19)) == 3
    assert len(module.get_asset_record(table, "db1", "a1")["openRuns"]) == 20


def test_a_retried_append_for_the_same_execution_adds_nothing(state):
    module, table = state
    put_asset(table, openRuns=[entry(n) for n in range(19)])
    assert module.append_open_run(table, "db1", "a1", entry(19)) == 3
    assert module.append_open_run(table, "db1", "a1", dict(entry(19), startedAt=1)) == 3
    runs = module.get_asset_record(table, "db1", "a1")["openRuns"]
    assert len(runs) == 20 and sum(1 for r in runs if r["executionId"] == "e19") == 1
    with pytest.raises(module.OpenRunsFull):
        module.append_open_run(table, "db1", "a1", entry(77))


def test_append_open_run_creates_the_list(state):
    module, table = state
    put_asset(table)
    assert module.append_open_run(table, "db1", "a1", entry(0)) == 3
    assert [r["runId"] for r in module.get_asset_record(table, "db1", "a1")["openRuns"]] == ["r0"]


def test_a_full_list_of_running_runs_is_never_dropped_from(state):
    # Amended with spec 6.9 (2026-12-14): 20 runs that are genuinely running (no endedAt, younger than the claim TTL)
    # still fill the list, and nothing is dropped from it.
    module, table = state
    put_asset(table, openRuns=[entry(n) for n in range(20)])
    with pytest.raises(module.OpenRunsFull):
        module.append_open_run(table, "db1", "a1", entry(99))
    assert [r["runId"] for r in module.get_asset_record(table, "db1", "a1")["openRuns"]] == [f"r{n}" for n in range(20)]


@pytest.mark.parametrize("ended", ["endedAt", "stale"])
def test_ended_and_stale_entries_do_not_count_and_are_kept(state, ended):
    module, table = state
    runs = [entry(n) for n in range(20)]
    if ended == "endedAt":
        runs[0]["endedAt"] = int(time.time())
    else:
        runs[0]["startedAt"] = int(time.time()) - module.CLAIM_TTL_SECONDS - 1  # an aborted or timed-out run
    put_asset(table, openRuns=runs)
    module.append_open_run(table, "db1", "a1", entry(99))
    kept = [r["runId"] for r in module.get_asset_record(table, "db1", "a1")["openRuns"]]
    assert kept == [f"r{n}" for n in range(20)] + ["r99"]  # the sweep still finds the ended entry


def test_twenty_five_failed_runs_do_not_lock_the_asset(state):
    module, table = state
    put_asset(table)
    for n in range(25):
        module.append_open_run(table, "db1", "a1", entry(n))
        assert module.stamp_open_run_ended(table, "db1", "a1", f"e{n}") is True
    module.append_open_run(table, "db1", "a1", entry(77))
    runs = module.get_asset_record(table, "db1", "a1")["openRuns"]
    assert len(runs) == 26 and module.active_open_runs(runs, int(time.time())) == 1


def test_the_physical_bound_still_holds(state):
    module, table = state
    runs = [dict(entry(n), endedAt=1) for n in range(module.OPEN_RUNS_PHYSICAL_MAX)]
    put_asset(table, openRuns=runs)
    with pytest.raises(module.OpenRunsFull):
        module.append_open_run(table, "db1", "a1", entry(999))


def test_stamping_a_missing_entry_is_a_no_op(state):
    module, table = state
    put_asset(table, openRuns=[entry(1)])
    assert module.stamp_open_run_ended(table, "db1", "a1", "e-other") is False
    assert module.stamp_open_run_ended(table, "db1", "a1", "e1") is True
    assert module.stamp_open_run_ended(table, "db1", "a1", "e1") is True
    assert "endedAt" in module.get_asset_record(table, "db1", "a1")["openRuns"][0]


def test_append_to_a_missing_record_creates_nothing(state):
    module, table = state
    with pytest.raises(module.AssetRecordMissing):
        module.append_open_run(table, "db1", "a1", entry(0))
    assert module.get_asset_record(table, "db1", "a1") is None


def test_concurrent_appends_never_pass_the_cap(state):
    module, table = state
    put_asset(table, openRuns=[entry(n) for n in range(18)])
    outcomes = []
    # DynamoDB applies the condition and the write of one UpdateItem atomically per item; moto does not (its check
    # and its write can interleave across threads), so the test serialises each UpdateItem the way the service does.
    # The reads append_open_run makes before its write still race freely.
    write_lock = threading.Lock()
    update_item = table.update_item

    def atomic_update_item(**kwargs):
        with write_lock:
            return update_item(**kwargs)

    table.update_item = atomic_update_item

    def append(n):
        try:
            module.append_open_run(table, "db1", "a1", entry(100 + n))
            outcomes.append("ok")
        except module.OpenRunsFull:
            outcomes.append("full")

    threads = [threading.Thread(target=append, args=(n,)) for n in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert outcomes.count("ok") == 2 and outcomes.count("full") == 4
    assert len(module.get_asset_record(table, "db1", "a1")["openRuns"]) == 20


def test_set_planned_at_only_for_the_pending_run(state):
    module, table = state
    put_asset(table, pendingWholeAssetRunId="run-1")
    assert module.set_planned_at(table, "db1", "a1", "run-2", NOW) is False
    assert "plannedAt" not in module.get_asset_record(table, "db1", "a1")
    assert module.set_planned_at(table, "db1", "a1", "run-1", NOW) is True
    assert module.get_asset_record(table, "db1", "a1")["plannedAt"] == NOW


def test_set_planned_at_without_a_pending_run(state):
    module, table = state
    put_asset(table)
    assert module.set_planned_at(table, "db1", "a1", "run-1", NOW) is False


def test_set_failure_reason(state):
    module, table = state
    assert module.set_failure_reason(table, "db1", "a1", "DataCatalogFolderConflict") is False
    assert module.get_asset_record(table, "db1", "a1") is None
    put_asset(table)
    assert module.set_failure_reason(table, "db1", "a1", "DataCatalogFolderConflict") is True
    assert module.get_asset_record(table, "db1", "a1")["failureReason"] == "DataCatalogFolderConflict"


def test_set_failure_reason_can_keep_the_code_a_step_recorded(state):
    module, table = state
    put_asset(table)
    assert module.set_failure_reason(table, "db1", "a1", "DataCatalogRunFailed", keep_existing=True) is True
    assert module.get_asset_record(table, "db1", "a1")["failureReason"] == "DataCatalogRunFailed"
    assert module.set_failure_reason(table, "db1", "a1", "DataCatalogCommitFailed") is True
    assert module.set_failure_reason(table, "db1", "a1", "DataCatalogRunFailed", keep_existing=True) is False
    assert module.get_asset_record(table, "db1", "a1")["failureReason"] == "DataCatalogCommitFailed"
    assert module.set_failure_reason(table, "db1", "none", "DataCatalogRunFailed", keep_existing=True) is False
    assert module.get_asset_record(table, "db1", "none") is None


def test_clear_pending_whole_asset_run_removes_only_the_marker_of_that_run(state):
    module, table = state
    pending = {"pendingWholeAssetRunId": "run-1", "pendingWholeAssetReason": "capabilityEnabled",
               "pendingSince": "2026-12-16T00:00:00Z", "plannedAt": "2026-12-16T00:00:05Z"}
    put_asset(table, **pending)
    assert module.clear_pending_whole_asset_run(table, "db1", "a1", "run-2") is False   # another run's marker
    assert module.get_asset_record(table, "db1", "a1")["pendingWholeAssetRunId"] == "run-1"
    assert module.clear_pending_whole_asset_run(table, "db1", "a1", "run-1") is True
    record = module.get_asset_record(table, "db1", "a1")
    assert not set(pending) & set(record)
    assert module.clear_pending_whole_asset_run(table, "db1", "a1", "run-1") is False   # already gone
    assert module.clear_pending_whole_asset_run(table, "db1", "gone", "run-1") is False  # no record, none created
    assert module.get_asset_record(table, "db1", "gone") is None
    assert module.clear_pending_whole_asset_run(table, "db1", "a1", None) is False


def test_state_constants_match_the_backend_module():
    constants = load_local("catalogConstants")
    path = os.path.join(REPO_ROOT, "backend", "backend", "handlers", "addon", "assetDataCatalog",
                        "dataCatalogState.py")
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    for name in ("ASSET_RECORD_KEY", "STATE_ENABLING", "STATE_ENABLED", "STATE_DEREGISTERING",
                 "STATE_DEREGISTERED", "CATALOG_LIST_PARTITION"):
        found = re.findall(rf'^{name} = "([^"]+)"', text, re.M)
        assert found == [getattr(constants, name)], name
    for name in ("OPEN_RUNS_MAX", "CLAIM_TTL_SECONDS", "COMMIT_LEASE_SECONDS"):
        found = re.findall(rf"^{name} = (\d+)", text, re.M)
        assert found == [str(getattr(constants, name))], name
    module = load_local("catalogState")
    assert module.partition_key("d", "a") == "d:a"
