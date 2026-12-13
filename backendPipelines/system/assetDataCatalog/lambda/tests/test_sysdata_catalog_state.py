#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The conditional writes of the catalog-state ASSET record (moto DynamoDB)."""

import os
import re
import threading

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
    return {"runId": f"r{n}", "runKey": f"k{n}", "executionId": f"e{n}", "startedAt": 1730000000 + n}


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


@pytest.mark.parametrize("stale", [True, False])
def test_a_full_list_is_never_dropped_from(state, stale):
    module, table = state
    runs = [entry(n) for n in range(20)]
    if stale:
        runs[0]["startedAt"] = 1730000000 - 43201
    put_asset(table, openRuns=runs)
    with pytest.raises(module.OpenRunsFull):
        module.append_open_run(table, "db1", "a1", entry(99))
    assert [r["runId"] for r in module.get_asset_record(table, "db1", "a1")["openRuns"]] == [f"r{n}" for n in range(20)]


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
