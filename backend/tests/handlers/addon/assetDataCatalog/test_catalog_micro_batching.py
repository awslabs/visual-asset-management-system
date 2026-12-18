# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Per-asset micro-batching (throughput item 2): at most one catalog run in flight and one waiting per asset, every
upload that arrives meanwhile joins the waiting run, the batching window delays its launch, and no file is lost in
the races the load test named (a file arriving while the pending run lists the asset, a redelivery, a crash between
the marker write and the send)."""

import json

import pytest

from backend.backend.handlers.addon.assetDataCatalog import (  # noqa: F401 - imported at collection, before fixtures
    assetDataCatalogFileSync, dataCatalogLaunches, dataCatalogState)
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogLaunches import launch_single_file, utc_iso
from backend.tests.handlers.addon.assetDataCatalog.dataCatalogSubscriberHarness import (
    UPLOAD_STAMP, asset_record, deliver, file_sync_event, invoke_file_sync, launch_ctx, put_object, s3_event,
    seed_data_catalog_asset, sent_messages)

pytestmark = pytest.mark.unit

PENDING = "0a1b2c3d" * 4
T0 = "2026-11-07T10:00:00Z"            # the clock fixture's time


def _upload(key, body=b"x"):
    return s3_event("ObjectCreated:Put", key, put_object(key, body, UPLOAD_STAMP))


def _launches():
    return [(m["relativeFileKey"], m["reason"], m["runId"]) for m in sent_messages()]


# ---------------------------------------------------------------------------------------------------------------
# One waiting run per asset
# ---------------------------------------------------------------------------------------------------------------

def test_a_stream_of_uploads_on_one_asset_is_one_run(data_catalog_env):
    for batch in range(5):
        invoke_file_sync([_upload(f"a1/s{batch}-{i}.csv") for i in range(10)])
    record = asset_record()
    assert _launches() == [("/", "coalesced", record["pendingWholeAssetRunId"])]
    assert record["pendingSince"] == T0 and record["pendingLaunchSentAt"] == T0


def test_each_asset_gets_its_own_waiting_run(data_catalog_env):
    seed_data_catalog_asset(asset="a2", root_key="a2/")
    invoke_file_sync([_upload("a1/x.csv"), _upload("a2/x.csv"), _upload("a1/y.csv"), _upload("a2/y.csv")])
    assert sorted((m["assetId"], m["relativeFileKey"]) for m in sent_messages()) == [("a1", "/"), ("a2", "/")]


def test_the_batching_window_delays_the_first_launch(data_catalog_env, monkeypatch, mocker):
    monkeypatch.setenv("DATA_CATALOG_LAUNCHER_BATCHING_WINDOW_SECONDS", "60")
    ctx = launch_ctx()
    send = mocker.spy(ctx.sqs_client, "send_message")
    assert launch_single_file(ctx, "db1", "a1", "/x.csv", "v1", "upload", event_time=T0) == "coalesced"
    assert launch_single_file(ctx, "db1", "a1", "/y.csv", "v2", "upload", event_time=T0) == "absorbed"
    [call] = send.call_args_list
    assert call.kwargs["DelaySeconds"] == 60 and json.loads(call.kwargs["MessageBody"])["relativeFileKey"] == "/"


@pytest.mark.parametrize("value, expected", [("0", 0), ("900", 900), ("901", 900), ("-1", 0), ("x", 60)])
def test_the_window_is_bounded_by_the_sqs_delay(monkeypatch, value, expected):
    monkeypatch.setenv("DATA_CATALOG_LAUNCHER_BATCHING_WINDOW_SECONDS", value)
    assert dataCatalogLaunches.batching_window_seconds() == expected


def test_a_repair_still_launches_one_file(data_catalog_env):
    ctx = launch_ctx()
    assert launch_single_file(ctx, "db1", "a1", "/x.csv", "v1", "catalogEdit", event_time=T0) == "sent"
    assert [(m["relativeFileKey"], m["reason"]) for m in sent_messages()] == [("/x.csv", "catalogEdit")]


# ---------------------------------------------------------------------------------------------------------------
# One in flight, one next: a file arriving while the pending run lists the asset
# ---------------------------------------------------------------------------------------------------------------

def test_a_file_after_the_listing_started_becomes_the_next_run_and_later_files_join_it(data_catalog_env):
    seed_data_catalog_asset(pendingWholeAssetRunId=PENDING, pendingWholeAssetReason="coalesced",
                            pendingSince="2026-11-07T09:59:00Z", plannedAt="2026-11-07T09:59:30Z")
    ctx = launch_ctx()
    outcomes = [launch_single_file(ctx, "db1", "a1", f"/f{i}.csv", f"v{i}", "upload",
                                   event_time="2026-11-07T09:59:45.000Z") for i in range(30)]
    record = asset_record()
    assert outcomes == ["coalesced"] + ["absorbed"] * 29
    assert record["pendingWholeAssetRunId"] == PENDING and record["plannedAt"] == "2026-11-07T09:59:30Z"
    assert _launches() == [("/", "coalesced", record["nextWholeAssetRunId"])]


def test_a_file_from_before_the_listing_is_seen_by_the_pending_run(data_catalog_env):
    seed_data_catalog_asset(pendingWholeAssetRunId=PENDING, pendingWholeAssetReason="coalesced",
                            pendingSince="2026-11-07T09:59:00Z", plannedAt="2026-11-07T09:59:30Z")
    assert launch_single_file(launch_ctx(), "db1", "a1", "/f.csv", "v", "upload",
                              event_time="2026-11-07T09:59:30.000Z") == "absorbed"
    assert "nextWholeAssetRunId" not in asset_record() and sent_messages() == []


def test_no_new_pending_run_is_recorded_while_a_next_run_waits(data_catalog_env):
    # The pending run committed (its marker is gone) and the next run has not been promoted yet: a new upload joins
    # the next run instead of recording a third.
    seed_data_catalog_asset(nextWholeAssetRunId="n" * 32, nextWholeAssetReason="coalesced", nextSince=T0,
                            nextLaunchSentAt=T0)
    assert launch_single_file(launch_ctx(), "db1", "a1", "/f.csv", "v", "upload", event_time=T0) == "absorbed"
    assert "pendingWholeAssetRunId" not in asset_record() and sent_messages() == []


def test_the_pending_run_committing_between_the_reads_records_a_new_pending_run(data_catalog_env, mocker):
    seed_data_catalog_asset(pendingWholeAssetRunId=PENDING, pendingWholeAssetReason="coalesced",
                            pendingSince="2026-11-07T09:59:00Z", plannedAt="2026-11-07T09:59:30Z")
    real = dataCatalogState._record_next_whole_asset_run

    def commit_first(table, *args, **kwargs):
        # The pending run commits just before the next-run write; that write's condition then fails.
        key = dataCatalogState.catalog_state_key("db1", "a1", "ASSET")
        table.update_item(Key=key, UpdateExpression="REMOVE pendingWholeAssetRunId, pendingWholeAssetReason, "
                                                    "pendingSince, plannedAt")
        return real(table, *args, **kwargs)
    mocker.patch.object(dataCatalogState, "_record_next_whole_asset_run", side_effect=commit_first)
    assert launch_single_file(launch_ctx(), "db1", "a1", "/f.csv", "v", "upload", event_time=T0) == "coalesced"
    record = asset_record()
    assert record["pendingWholeAssetRunId"] != PENDING and "nextWholeAssetRunId" not in record
    assert _launches() == [("/", "coalesced", record["pendingWholeAssetRunId"])]


def test_a_schema_change_joining_the_next_run_makes_it_a_schema_change_run(data_catalog_env):
    seed_data_catalog_asset(pendingWholeAssetRunId=PENDING, pendingWholeAssetReason="coalesced",
                            pendingSince="2026-11-07T09:59:00Z", plannedAt="2026-11-07T09:59:30Z",
                            nextWholeAssetRunId="n" * 32, nextWholeAssetReason="coalesced", nextSince=T0,
                            nextLaunchSentAt=T0)
    state = launch_ctx()
    assert dataCatalogState.send_whole_asset_run(state.state_table, state.sqs_client, state.queue_url, "db1", "a1",
                                                 "schemaChange", T0) == "absorbed"
    assert asset_record()["nextWholeAssetReason"] == "schemaChange" and sent_messages() == []


# ---------------------------------------------------------------------------------------------------------------
# A redelivery and a crash between the marker write and the send
# ---------------------------------------------------------------------------------------------------------------

def test_a_redelivered_record_adds_no_second_run(data_catalog_env):
    event = file_sync_event([_upload("a1/x.csv")])
    deliver(event)
    deliver(event)
    assert len(sent_messages()) == 1


def test_a_crash_between_the_marker_write_and_the_send_loses_no_file(data_catalog_env, clock, mocker):
    sqs = launch_ctx().sqs_client
    real_send = sqs.send_message
    crashes = [True]

    def send_once_crashing(**kwargs):
        if crashes.pop() if crashes else False:
            raise RuntimeError("the function timed out")
        return real_send(**kwargs)
    mocker.patch.object(sqs, "send_message", side_effect=send_once_crashing)
    event = file_sync_event([_upload("a1/x.csv")])
    out = deliver(event)
    assert out["batchItemFailures"] == [{"itemIdentifier": "m0"}]          # the record is redelivered
    record = asset_record()
    assert record["pendingWholeAssetRunId"] and dataCatalogState.PENDING_LAUNCH_SENT_AT not in record
    assert sent_messages() == []
    clock.advance(dataCatalogState.LOST_LAUNCH_AFTER_SECONDS + 1)          # the queue's redelivery comes later
    assert deliver(event).get("batchItemFailures", []) == []
    assert _launches() == [("/", "coalesced", record["pendingWholeAssetRunId"])]
    assert asset_record()[dataCatalogState.PENDING_LAUNCH_SENT_AT] == utc_iso(clock.now)


def test_a_sender_still_between_the_two_calls_is_not_doubled(data_catalog_env):
    # A marker younger than LOST_LAUNCH_AFTER_SECONDS with no stamp: its sender may still send it.
    seed_data_catalog_asset(pendingWholeAssetRunId=PENDING, pendingWholeAssetReason="coalesced", pendingSince=T0)
    assert launch_single_file(launch_ctx(), "db1", "a1", "/f.csv", "v", "upload", event_time=T0) == "absorbed"
    assert sent_messages() == []


def test_a_lost_next_run_launch_is_sent_again(data_catalog_env):
    seed_data_catalog_asset(pendingWholeAssetRunId=PENDING, pendingWholeAssetReason="coalesced",
                            pendingSince="2026-11-07T09:58:00Z", plannedAt="2026-11-07T09:58:30Z",
                            nextWholeAssetRunId="n" * 32, nextWholeAssetReason="coalesced",
                            nextSince="2026-11-07T09:59:00Z")             # no nextLaunchSentAt, 60 s old
    assert launch_single_file(launch_ctx(), "db1", "a1", "/f.csv", "v", "upload", event_time=T0) == "absorbed"
    assert _launches() == [("/", "coalesced", "n" * 32)]
    assert asset_record()[dataCatalogState.NEXT_LAUNCH_SENT_AT] == T0


def test_a_stamp_an_earlier_run_left_does_not_hide_a_new_markers_lost_launch(data_catalog_env):
    # The prune function records a pending run without touching the send stamp the committed run left behind.
    seed_data_catalog_asset(pendingWholeAssetRunId=PENDING, pendingWholeAssetReason="reconcile",
                            pendingSince="2026-11-07T09:59:00Z", pendingLaunchSentAt="2026-11-07T09:00:00Z")
    state = launch_ctx()
    assert dataCatalogState.resend_pending_whole_asset_run(state.state_table, state.sqs_client, state.queue_url,
                                                           "db1", "a1", now_epoch=clock_now()) is True
    assert _launches() == [("/", "reconcile", PENDING)]


def test_a_launch_stamped_as_sent_is_not_sent_again_by_each_asset_write(data_catalog_env):
    # Load test P3: every asset-table write re-sent the pending run, and each copy waited for a slot.
    seed_data_catalog_asset(pendingWholeAssetRunId=PENDING, pendingWholeAssetReason="capabilityEnabled",
                            pendingSince="2026-11-07T09:50:00Z", pendingLaunchSentAt="2026-11-07T09:50:00Z")
    state = launch_ctx()
    for _ in range(10):
        assert dataCatalogState.resend_pending_whole_asset_run(
            state.state_table, state.sqs_client, state.queue_url, "db1", "a1", min_age_seconds=120,
            now_epoch=clock_now()) is False
    assert sent_messages() == []


def clock_now():
    return 1794045600.0
