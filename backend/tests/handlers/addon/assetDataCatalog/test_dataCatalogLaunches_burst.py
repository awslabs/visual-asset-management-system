# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Burst coalescing of the file subscriber's single-file launches (spec 6.5): the 60 s window across queue batches,
its restart and the race on it, absorption by a pending whole-asset run, and what an overwritten key launches."""

import os
import re
from types import SimpleNamespace

import pytest

from backend.backend.handlers.addon.assetDataCatalog import (  # noqa: F401 - imported at collection, before the fixtures
    assetDataCatalogFileSync, dataCatalogLaunches)
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogKeys import single_file_run_id
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogLaunches import (
    burst_weight, increment_burst_window, launch_single_file)
from backend.tests.handlers.addon.assetDataCatalog.dataCatalogSubscriberHarness import (
    UPLOAD_STAMP, asset_record, invoke_file_sync, launch_ctx, put_object, s3_event, seed_data_catalog_asset,
    sent_messages, stamp)

pytestmark = pytest.mark.unit

def test_burst_weight():
    assert burst_weight("workflowExecution", "wf-other") == 20
    assert burst_weight("workflowExecution", "") == 20
    assert [burst_weight(s, "") for s in ("upload", "direct", "fileCopy", "fileUnarchive")] == [1, 1, 1, 1]

def test_window_crosses_the_threshold_across_esm_batches(data_catalog_env):
    for batch in range(3):  # three batches of 10 messages, one new key each
        invoke_file_sync([s3_event("ObjectCreated:Put", f"a1/f{batch}{i}.csv",
                                   put_object(f"a1/f{batch}{i}.csv", b"x", UPLOAD_STAMP)) for i in range(10)])
    sent = sent_messages()
    assert [m["reason"] for m in sent].count("upload") == 20
    assert [(m["reason"], m["relativeFileKey"]) for m in sent if m["relativeFileKey"] == "/"] == [("coalesced", "/")]
    assert [m for m in sent if "triggerType" in m] == []               # the launcher marks every run
    rec = asset_record()                                               # records 22-30 absorbed
    assert rec["pendingWholeAssetReason"] == "coalesced" and "plannedAt" not in rec
    assert rec["singleFileWindowCount"] == 21

def test_window_restarts_after_60_seconds(data_catalog_env, clock):
    ctx = launch_ctx()
    assert increment_burst_window(ctx.state_table, "db1", "a1", clock.now, 1) == 1
    assert increment_burst_window(ctx.state_table, "db1", "a1", clock.now + 59, 1) == 2
    assert increment_burst_window(ctx.state_table, "db1", "a1", clock.now + 61, 1) == 1
    assert asset_record()["singleFileWindowStart"] == 1794045661

def test_concurrent_restart_retries_the_add_once(data_catalog_env, clock):
    seed_data_catalog_asset(singleFileWindowStart=1794045480, singleFileWindowCount=7)   # expired 120 s ago
    table = launch_ctx().state_table; calls = []
    real = table.update_item
    def racing_update(**kw):
        calls.append(kw["UpdateExpression"].split()[0])
        if len(calls) == 2:                                            # a concurrent restart lands before the SET
            real(Key=kw["Key"], UpdateExpression="SET singleFileWindowStart = :n, singleFileWindowCount = :c",
                 ExpressionAttributeValues={":n": 1794045600, ":c": 1})
        return real(**kw)
    proxy = SimpleNamespace(update_item=racing_update)
    assert increment_burst_window(proxy, "db1", "a1", clock.now, 1) == 2
    assert calls == ["ADD", "SET", "ADD"]

def test_other_workflow_record_coalesces_from_its_second_file(data_catalog_env):
    md = stamp("workflowExecution", "wf-other")
    invoke_file_sync([s3_event("ObjectCreated:Put", "a1/o1.csv", put_object("a1/o1.csv", b"x", md))])
    assert asset_record()["singleFileWindowCount"] == 20
    invoke_file_sync([s3_event("ObjectCreated:Put", "a1/o2.csv", put_object("a1/o2.csv", b"x", md))])
    assert asset_record()["singleFileWindowCount"] == 40
    assert [(m["relativeFileKey"], m["reason"]) for m in sent_messages()] == [("/o1.csv", "upload"),
                                                                             ("/", "coalesced")]

def test_records_before_planned_at_are_absorbed_and_later_ones_launch(data_catalog_env):
    seed_data_catalog_asset(pendingWholeAssetRunId="0a1b2c3d" * 4, pendingWholeAssetReason="coalesced",
                         pendingSince="2026-11-07T10:00:00Z", plannedAt="2026-11-07T10:00:30Z")
    ctx = launch_ctx()
    assert launch_single_file(ctx, "db1", "a1", "/a.csv", "va", "upload",
                              event_time="2026-11-07T10:00:30.000Z") == "absorbed"
    assert launch_single_file(ctx, "db1", "a1", "/b.csv", "vb", "upload",
                              event_time="2026-11-07T10:00:31.000Z") == "sent"
    assert [m["relativeFileKey"] for m in sent_messages()] == ["/b.csv"]

def test_absorbed_records_do_not_increment_the_window(data_catalog_env):
    seed_data_catalog_asset(pendingWholeAssetRunId="0a1b2c3d" * 4, pendingWholeAssetReason="reconcile",
                         pendingSince="2026-11-07T09:59:00Z")          # plannedAt absent
    ctx = launch_ctx()
    outcomes = [launch_single_file(ctx, "db1", "a1", f"/f{i}.csv", f"v{i}", "upload",
                                   event_time="2026-11-07T10:00:00.000Z") for i in range(25)]
    assert outcomes == ["absorbed"] * 25
    assert "singleFileWindowCount" not in asset_record() and sent_messages() == []

def test_coalescing_calls_send_whole_asset_run_with_the_context(data_catalog_env, mocker):
    spy = mocker.patch.object(dataCatalogLaunches.dataCatalogState, "send_whole_asset_run",
                              wraps=dataCatalogLaunches.dataCatalogState.send_whole_asset_run)
    ctx = launch_ctx()
    outcomes = [launch_single_file(ctx, "db1", "a1", f"/f{i}.csv", f"v{i}", "upload",
                                   event_time="2026-11-07T10:00:00.000Z") for i in range(21)]
    assert outcomes == ["sent"] * 20 + ["coalesced"] and spy.call_count == 1
    assert spy.call_args.args[2:] == (os.environ["ASSET_DATA_CATALOG_LAUNCHER_QUEUE_URL"], "db1", "a1", "coalesced",
                                      "2026-11-07T10:00:00Z")
    assert re.fullmatch(r"[0-9a-f]{32}", asset_record()["pendingWholeAssetRunId"])     # uuid4().hex, R2
# The whole-asset outcomes after plannedAt (sentUnrecorded for schemaChange, absorbed otherwise) are Task 29's tests.

# Review Focus line 4
def test_twenty_overwrites_of_one_key_launch_only_current_versions(data_catalog_env):
    versions = [put_object("a1/x.csv", bytes([n]), UPLOAD_STAMP) for n in range(20)]
    invoke_file_sync([s3_event("ObjectCreated:Put", "a1/x.csv", v) for v in versions[:10]])
    invoke_file_sync([s3_event("ObjectCreated:Put", "a1/x.csv", v) for v in versions[10:]])
    sent = sent_messages()  # one per invocation: identical runIds are sent once per invocation and counted once
    assert {m["runId"] for m in sent} == {single_file_run_id("db1", "a1", "/x.csv", versions[-1])}
    assert len(sent) == 2 and asset_record()["singleFileWindowCount"] == 2

def test_overwrites_processed_as_they_land_coalesce_at_the_twenty_first(data_catalog_env):
    versions = []
    for n in range(21):                                                # each event routed before the next write
        versions.append(put_object("a1/x.csv", bytes([n]), UPLOAD_STAMP))
        invoke_file_sync([s3_event("ObjectCreated:Put", "a1/x.csv", versions[-1])])
    sent = sent_messages()
    assert [m["runId"] for m in sent if m["relativeFileKey"] == "/x.csv"] == [
        single_file_run_id("db1", "a1", "/x.csv", v) for v in versions[:20]]
    assert [(m["relativeFileKey"], m["reason"]) for m in sent if m["relativeFileKey"] == "/"] == [("/", "coalesced")]