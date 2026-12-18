# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Every DynamoDB call the asset reconciler makes, per table, is one its role is granted (RC-55).

``ASSET_SYNC_GRANTS`` mirrors ``ASSET_SYNC_DYNAMO_CALLS`` in
``infra/lib/nestedStacks/addon/assetDataCatalog/lambdaBuilder/assetDataCatalogFunctions.ts``, the exact DynamoDB
statements of the role (pinned there by ``infra/test/addon/assetDataCatalog/assetDataCatalogIam.test.ts``); its keys
are ``assetDataCatalogState``, ``asset``, ``assetLocationIndex``, ``s3AssetBuckets``, ``s3AssetBucketsByName`` and
``workflowExecutionInputsByAsset``, in that order. The three bucket and location entries are read by the enable path
(Task 30b): the registration by its ``bucketId``, the registrations that share the S3 bucket, and the locations nested
in the asset's. The removal paths read none of them, so those entries are recorded by the enable cases. A new DynamoDB call on a removal path therefore fails here first, naming the grant to add.

Each table of the world is wrapped in a recorder that forwards to the moto table and notes ``(table, action)``;
nothing the handler reads is patched out, so a call a shared helper (``dataCatalogState``) makes is recorded too.
"""

import json
import pytest

from backend.backend.handlers.addon.assetDataCatalog import (  # noqa: F401 - imported at collection, as the shells do
    assetDataCatalogAssetSync, dataCatalogFileRouting, dataCatalogKeys, dataCatalogState)
from backend.tests.handlers.addon.assetDataCatalog import assetSyncWorld as w

pytestmark = pytest.mark.unit

ASSET_SYNC_GRANTS = {
    "catalogState": {"GetItem", "Query", "PutItem", "UpdateItem", "DeleteItem", "BatchWriteItem"},
    "asset": {"GetItem"},
    "asset/index/AssetLocationGSI": {"Query"},
    "s3AssetBuckets": {"Query"},
    "s3AssetBuckets/index/bucketNameGSI": {"Query"},
    "workflowExecutionInputs/index/WorkflowExecInputsByAssetGSI": {"Query"},
}

ENABLE_PATH_ONLY = {"asset/index/AssetLocationGSI", "s3AssetBuckets", "s3AssetBuckets/index/bucketNameGSI"}


class _Client:
    def __init__(self, recorder):
        self._recorder = recorder

    def batch_write_item(self, **kwargs):
        self._recorder.record("BatchWriteItem")
        return self._recorder._table.meta.client.batch_write_item(**kwargs)

    def query(self, **kwargs):
        # The nested-location read queries the asset table's location index through the table's client.
        self._recorder.record("Query", kwargs.get("IndexName"))
        return self._recorder._table.meta.client.query(**kwargs)


class _Meta:
    def __init__(self, recorder):
        self.client = _Client(recorder)


class Recorder:
    """A table resource that records each call as (logical table, IAM action) and forwards it."""

    def __init__(self, table, logical, calls):
        self._table, self._logical, self._calls = table, logical, calls
        self.name = table.name
        self.meta = _Meta(self)

    def record(self, action, index=None):
        self._calls.add((f"{self._logical}/index/{index}" if index else self._logical, action))

    def get_item(self, **kwargs):
        self.record("GetItem")
        return self._table.get_item(**kwargs)

    def query(self, **kwargs):
        self.record("Query", kwargs.get("IndexName"))
        return self._table.query(**kwargs)

    def put_item(self, **kwargs):
        self.record("PutItem")
        return self._table.put_item(**kwargs)

    def update_item(self, **kwargs):
        self.record("UpdateItem")
        return self._table.update_item(**kwargs)

    def delete_item(self, **kwargs):
        self.record("DeleteItem")
        return self._table.delete_item(**kwargs)

    def scan(self, **kwargs):
        self.record("Scan")
        return self._table.scan(**kwargs)


@pytest.fixture
def recorded(asset_sync, monkeypatch):
    calls = set()
    module = asset_sync.module
    monkeypatch.setattr(module, "asset_table", Recorder(asset_sync.asset_table, "asset", calls))
    monkeypatch.setattr(module, "state_table", Recorder(asset_sync.state_table, "catalogState", calls))
    monkeypatch.setattr(module, "inputs_table", Recorder(
        asset_sync.inputs_table, "workflowExecutionInputs", calls))
    monkeypatch.setattr(module, "bucket_table", Recorder(asset_sync.bucket_table, "s3AssetBuckets", calls))
    return asset_sync, calls


def _run_every_enable_case(world, monkeypatch):
    """First enable (an asset with a file), a re-registration and a lease held by another owner."""
    from unittest.mock import MagicMock

    from backend.tests.handlers.addon.assetDataCatalog import test_asset_sync_enable as enable_cases

    module = world.module
    monkeypatch.setenv("ASSET_DATA_CATALOG_LAUNCHER_QUEUE_URL", enable_cases.LAUNCHER_URL)
    monkeypatch.setattr(module, "run_preflight", MagicMock(return_value=enable_cases.PreflightResult(True, None)))
    # the coverage diff's own calls are held to the grant by test_coverage_diff_calls_only_the_granted_dynamodb_actions
    monkeypatch.setattr(module, "run_coverage_diff", MagicMock(return_value=enable_cases.NOTHING_LAUNCHED))
    monkeypatch.setattr(module.assetLocations, "index_ready", lambda *args, **kwargs: True)
    module.assetLocations._nested_cache.clear()
    world.seed_registration()
    world.seed_asset(bucketId="b1", assetLocation={"Key": enable_cases.ROOT})
    script = enable_cases.S3(world)
    script.listing = [enable_cases.page(enable_cases.ROOT + "raw/x.csv")]
    assert module.reconcile_asset("db1", "a1") == "launched"
    # re-registration of a catalogued asset after a removal
    world.remove_asset_rows()
    world.seed_asset(bucketId="b1", assetLocation={"Key": enable_cases.ROOT})
    world.state_table.delete_item(Key=w_key(world))
    enable_cases.seed_catalogued(world)
    assert module.reconcile_asset("db1", "a1") == "reregistered"
    # a lease another owner holds
    world.state_table.update_item(Key=w_key(world), UpdateExpression="SET #st = :s, commitLeaseOwner = :o, "
                                  "commitLeaseExpiresAt = :e", ExpressionAttributeNames={"#st": "state"},
                                  ExpressionAttributeValues={
                                      ":s": "deregistered", ":o": "other", ":e": w.NOW + 600})
    assert module.reconcile_asset("db1", "a1") == "leaseHeld"


def w_key(world):
    st = world.module.dataCatalogState
    return st.catalog_state_key("db1", "a1", st.ASSET_RECORD_KEY)


def _run_every_removal_case(world):
    module = world.module
    # capability removed, with an open run to find through both sources
    world.seed_standard(openRuns=[{"executionId": "e1"}])
    world.seed_asset(capabilities=[])
    world.seed_execution_input("e2", w.NOW - 10)
    assert module.reconcile_asset("db1", "a1") == "deregistered"
    # the second pass of it
    assert module.reconcile_asset("db1", "a1", 2) == "cleaned"
    # archived
    world.seed_standard()
    world.remove_asset_rows()
    world.seed_asset(archived=True)
    assert module.reconcile_asset("db1", "a1") == "deregistered"
    # permanently deleted, then its second pass
    world.seed_standard()
    world.remove_asset_rows()
    assert module.reconcile_asset("db1", "a1") == "gone"
    assert module.reconcile_asset("db1", "a1", 2) == "cleaned"
    # a stream record that exits early, and one that never catalogued
    world.seed_standard()
    message = json.loads(json.loads(w.stream_body("MODIFY", module=module, new_image=w.capability_image(True)))["Message"])
    assert module.process_stream_record(message) == "unchanged"
    world.remove_asset_rows()
    assert module.reconcile_asset("db1", "a1") == "gone"


def test_asset_sync_calls_only_the_granted_dynamodb_actions(recorded):
    world, calls = recorded
    _run_every_removal_case(world)
    ungranted = sorted((table, action) for table, action in calls if action not in ASSET_SYNC_GRANTS.get(table, set()))
    assert not ungranted, f"add these to ASSET_SYNC_DYNAMO_CALLS and assetSyncDynamoStatements: {ungranted}"


def test_the_recorder_sees_every_table_the_handler_reads(recorded):
    world, calls = recorded
    _run_every_removal_case(world)
    tables = {table for table, _action in calls}
    assert {"catalogState", "asset", "workflowExecutionInputs/index/WorkflowExecInputsByAssetGSI"} <= tables
    # the lease and the state writes are among the recorded calls, and the partition delete is a batch write
    assert {("catalogState", "UpdateItem"), ("catalogState", "BatchWriteItem"), ("catalogState", "Query"),
            ("catalogState", "GetItem")} <= calls
    # the enable path's three entries are not read by a removal path
    assert not tables & ENABLE_PATH_ONLY



def test_enable_calls_only_the_granted_dynamodb_actions(recorded, monkeypatch):
    world, calls = recorded
    _run_every_enable_case(world, monkeypatch)
    ungranted = sorted((table, action) for table, action in calls if action not in ASSET_SYNC_GRANTS.get(table, set()))
    assert not ungranted, f"add these to ASSET_SYNC_DYNAMO_CALLS and assetSyncDynamoStatements: {ungranted}"


def test_enable_reads_registration_and_location_index(recorded, monkeypatch):
    world, calls = recorded
    _run_every_enable_case(world, monkeypatch)
    assert ("s3AssetBuckets", "Query") in calls
    assert ("asset/index/AssetLocationGSI", "Query") in calls


# --------------------------------------------------------------------------------------------------------------
# The coverage diff (Task 44a) runs inside asset sync and inside the sweep, so its calls are held to this role.
# --------------------------------------------------------------------------------------------------------------

@pytest.fixture
def diff_recorded(data_catalog_env, prune_stub):
    from unittest.mock import MagicMock

    from backend.backend.handlers.addon.assetDataCatalog.dataCatalogCoverageDiff import CoverageContext
    from backend.tests.handlers.addon.assetDataCatalog.dataCatalogSubscriberHarness import launch_ctx

    env = data_catalog_env
    calls = set()
    state = Recorder(env.state_table, "catalogState", calls)
    ctx = CoverageContext(env.s3, state, Recorder(env.asset_table, "asset", calls),
                          Recorder(env.bucket_table, "s3AssetBuckets", calls), MagicMock(),
                          "assetDataCatalogPrune", launch_ctx())
    ctx.launch_ctx.state_table = state
    return ctx, calls


def test_coverage_diff_calls_only_the_granted_dynamodb_actions(diff_recorded, mocker):
    from backend.backend.handlers.addon.assetDataCatalog.dataCatalogCoverageDiff import run_coverage_diff
    from backend.tests.handlers.addon.assetDataCatalog import test_dataCatalogCoverageDiff as cases
    from backend.tests.handlers.addon.assetDataCatalog.dataCatalogSubscriberHarness import (
        UPLOAD_STAMP, archive_object, put_object, seed_data_catalog_asset, seed_file_record, seed_table_record)

    ctx, calls = diff_recorded
    # a changed file, a removed one (archived and gone), a row with no part, and a burst past the threshold
    put_object("a1/a.csv", b"new", UPLOAD_STAMP)
    seed_file_record("/a.csv", "v0", hints={"sourceSize": 1, "sourceETag": '"old"',
                                            "sourceLastModified": "2026-11-06T10:00:00Z"})
    put_object("a1/arch.csv", b"x", UPLOAD_STAMP)
    archive_object("a1/arch.csv")
    seed_file_record("/arch.csv", "v1")
    seed_file_record("/gone.csv", "v1")
    seed_table_record("t", "aaaaaaaaaaaa")
    cases.seed_listed_file("/b.csv", "vb", ("t",))
    seed_data_catalog_asset(coverageCheckDue=True)
    run_coverage_diff(ctx, "db1", "a1", "a1/")
    for index in range(21):
        put_object(f"a1/burst{index:02d}.csv", b"x", UPLOAD_STAMP)
    run_coverage_diff(ctx, "db1", "a1", "a1/")
    ungranted = sorted((table, action) for table, action in calls if action not in ASSET_SYNC_GRANTS.get(table, set()))
    assert not ungranted, f"the coverage diff makes calls the asset sync role is not granted: {ungranted}"
    # control: the recorder sees all three tables and the location index
    assert {"catalogState", "asset", "s3AssetBuckets", "asset/index/AssetLocationGSI"} <= {t for t, _a in calls}
    assert {("catalogState", "Query"), ("catalogState", "UpdateItem"), ("catalogState", "DeleteItem"),
            ("catalogState", "GetItem")} <= calls
