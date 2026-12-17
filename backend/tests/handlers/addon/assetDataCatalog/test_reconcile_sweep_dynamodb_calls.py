# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Every DynamoDB call the reconcile sweep makes, per table, is one its role is granted.

``SWEEP_GRANTS`` mirrors ``RECONCILE_SWEEP_DYNAMO_CALLS`` in
``infra/lib/nestedStacks/addon/assetDataCatalog/lambdaBuilder/assetDataCatalogFunctions.ts`` (the statements
``reconcileSweepDynamoStatements`` names, pinned by ``infra/test/addon/assetDataCatalog/assetDataCatalogIam.test.ts``):
its keys are ``assetDataCatalogState``, ``assetDataCatalogStateIndexes``, ``asset``, ``assetLocationIndex``,
``s3AssetBuckets`` and ``s3AssetBucketsByName``. The state table is never put to or batch-written, and its three
indexes are only queried.
The sweep attributes no key to an asset, so it has no ``assetIdGSI`` entry.

The sweep's three tables are wrapped in recorders that forward to the moto tables and note ``(table, action)``;
nothing the handler reads is patched out, and the coverage diff runs for real, so its calls are recorded too.
"""

import pytest

from backend.backend.handlers.addon.assetDataCatalog import assetDataCatalogReconcileSweep as sweep_module
from backend.tests.handlers.addon.assetDataCatalog import test_assetDataCatalogReconcileSweep as cases
from backend.tests.handlers.addon.assetDataCatalog.test_asset_sync_dynamodb_calls import Recorder
from backend.tests.handlers.addon.assetDataCatalog.test_assetDataCatalogReconcileSweep import (  # noqa: F401
    sweep_env)

pytestmark = pytest.mark.unit

SWEEP_GRANTS = {
    "catalogState": {"GetItem", "Query", "UpdateItem", "DeleteItem", "Scan"},
    "catalogState/index/CatalogedAssetsGSI": {"Query"},
    "catalogState/index/CatalogedAssetsByDatabaseGSI": {"Query"},
    "catalogState/index/DeregisteredAssetsGSI": {"Query"},
    "asset": {"GetItem", "Scan"},
    "asset/index/AssetLocationGSI": {"Query"},
    "s3AssetBuckets": {"GetItem", "Query"},
    "s3AssetBuckets/index/bucketNameGSI": {"Query"},
}


@pytest.fixture
def recorded(sweep_env, monkeypatch):
    calls = set()
    monkeypatch.setattr(sweep_module, "asset_table", Recorder(sweep_env.asset_table, "asset", calls))
    monkeypatch.setattr(sweep_module, "state_table", Recorder(sweep_env.state_table, "catalogState", calls))
    monkeypatch.setattr(sweep_module, "bucket_table", Recorder(sweep_env.bucket_table, "s3AssetBuckets", calls))
    return calls


def _drive_every_case(prune_stub):
    from backend.backend.handlers.addon.assetDataCatalog.dataCatalogKeys import asset_key, db_key
    from backend.tests.handlers.addon.assetDataCatalog.dataCatalogSubscriberHarness import (
        UPLOAD_STAMP, put_object, seed_data_catalog_asset, seed_file_record, set_index_ready)

    invoke = cases.invoke
    # a record gone, a synthetic record, the orphan purge
    cases.delete_record("db1", "a1")
    cases.seed_orphan_table()
    invoke({"operation": "both"})
    # a custom root diffed for real (M23), with a file row whose object is gone
    cases.use_real_coverage_diff()
    seed_data_catalog_asset(root_key="data/a1/", indexed=False)
    cases.seed_record(coverageCheckDue=True)
    set_index_ready(True)                     # the nested-location read goes through the location index
    seed_file_record("/x.csv", "v1")
    put_object("data/a1/new.csv", b"x", UPLOAD_STAMP)
    invoke({"operation": "enqueue"})
    # a stale pending run, schema drift, a superseded folder, finished open runs, append-pending
    seed_data_catalog_asset()
    put_object("a1/catalog/schema.json", b'{"schemaVersion": 1, "tables": []}', UPLOAD_STAMP)
    cases.seed_table_superseded("t", cases.NOW - 661)
    cases.seed_record(schemaVersionId="older", pendingReprocessRunId="r9", pendingReprocessSince=cases.iso(cases.NOW - 1300),
                      openRuns=[cases.entry(run_id="r0", run_key="k0", execution_id="e0", age=60), cases.entry()],
                      appendPendingRunIds={"r1"})
    cases.details["e1"] = (200, "FAILED")
    invoke({"operation": "enqueue"})
    # the deregistered phase and the database scope
    cases.seed_record(state="deregistered", appendPendingRunIds={"r4"}, openRuns=[])
    invoke({"operation": "enqueue", "databaseId": "db1"})
    invoke({"operation": "enqueue", "backfillDeregistered": True})
    cases.glue_tables.append(f"a_{asset_key('db1', 'gone')}_t")
    cases.glue_partitions.append([db_key("db1"), asset_key("db1", "gone")])
    invoke({"operation": "purgeOrphans"})


def test_sweep_calls_only_the_granted_dynamodb_actions(recorded, prune_stub):
    _drive_every_case(prune_stub)
    ungranted = sorted((table, action) for table, action in recorded
                       if action not in SWEEP_GRANTS.get(table, set()))
    assert not ungranted, f"add these to RECONCILE_SWEEP_DYNAMO_CALLS and reconcileSweepDynamoStatements: {ungranted}"


def test_the_recorder_sees_every_table_and_index_the_sweep_reads(recorded, prune_stub):
    _drive_every_case(prune_stub)
    tables = {table for table, _action in recorded}
    assert {"catalogState", "catalogState/index/CatalogedAssetsGSI", "catalogState/index/CatalogedAssetsByDatabaseGSI",
            "asset", "s3AssetBuckets", "asset/index/AssetLocationGSI"} <= tables
    assert {("catalogState", "Scan"), ("asset", "Scan"), ("catalogState", "UpdateItem")} <= recorded
    assert ("catalogState/index/DeregisteredAssetsGSI", "Query") in recorded
