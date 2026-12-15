# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Every DynamoDB call the asset reconciler makes, per table, is one its role is granted (RC-55).

``ASSET_SYNC_GRANTS`` mirrors ``ASSET_SYNC_DYNAMO_CALLS`` in
``infra/lib/nestedStacks/addon/assetDataCatalog/lambdaBuilder/assetDataCatalogFunctions.ts``, the exact DynamoDB
statements of the role (pinned there by ``infra/test/addon/assetDataCatalog/assetDataCatalogIam.test.ts``); its keys
are ``datasetCatalogState``, ``asset``, ``assetLocationIndex``, ``s3AssetBuckets``, ``s3AssetBucketsByName`` and
``workflowExecutionInputsByAsset``, in that order. The three bucket and location entries are read by the enable path
(Task 30b): the registration by its ``bucketId``, the registrations that share the S3 bucket, and the locations nested
in the asset's. The removal paths of this task read none of them, so those entries are first recorded by Task 30b's
cases. A new DynamoDB call on a removal path therefore fails here first, naming the grant to add.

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


@pytest.fixture
def recorded(asset_sync, monkeypatch):
    calls = set()
    module = asset_sync.module
    monkeypatch.setattr(module, "asset_table", Recorder(asset_sync.asset_table, "asset", calls))
    monkeypatch.setattr(module, "state_table", Recorder(asset_sync.state_table, "catalogState", calls))
    monkeypatch.setattr(module, "inputs_table", Recorder(
        asset_sync.inputs_table, "workflowExecutionInputs", calls))
    return asset_sync, calls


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

