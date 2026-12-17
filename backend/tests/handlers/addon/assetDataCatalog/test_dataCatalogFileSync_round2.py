# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Round 2 of the file subscriber (static review findings): no file left in no run, a missing prune name that fails
only removals, a removal that yields to a restore, event-time order, redelivery that does not add burst weight twice,
a bounded retry for an asset that is not visible yet, and a bound on one key's history."""

from unittest.mock import MagicMock

import pytest

from backend.backend.handlers.addon.assetDataCatalog import (  # noqa: F401 - imported at collection, before fixtures
    assetDataCatalogFileSync, dataCatalogFileRouting, dataCatalogLaunches)
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogFileRouting import (
    KeyHistoryTooLongError, classify_key_truth)
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogLaunches import launch_single_file
from backend.tests.handlers.addon.assetDataCatalog.dataCatalogSubscriberHarness import (
    UPLOAD_STAMP, archive_object, asset_record, binding, deliver, file_sync_event, invoke_file_sync, launch_ctx,
    put_object, restore_object, s3_event, seed_data_catalog_asset, seed_file_record, sent_messages, stamp)

pytestmark = pytest.mark.unit


def test_h1_file_newer_than_a_planned_pending_run_is_launched_when_the_window_is_full(data_catalog_env):
    # The pending run has listed the asset (plannedAt set) and the window is already at 20, so this file is past
    # the threshold. send_whole_asset_run answers "absorbed" for it; the file must not be left in no run.
    seed_data_catalog_asset(pendingWholeAssetRunId="0a1b2c3d" * 4, pendingWholeAssetReason="coalesced",
                            pendingSince="2026-11-07T09:59:00Z", plannedAt="2026-11-07T09:59:30Z",
                            singleFileWindowStart=1794045590, singleFileWindowCount=20)
    ctx = launch_ctx()
    outcome = launch_single_file(ctx, "db1", "a1", "/late.csv", "v1", "upload", event_time="2026-11-07T10:00:00.000Z")
    assert outcome == "sent"
    assert [(m["relativeFileKey"], m["reason"]) for m in sent_messages()] == [("/late.csv", "upload")]


def test_h1_handler_audits_and_counts_a_coalesce_only_when_a_run_was_requested(data_catalog_env, mocker):
    audit = mocker.patch.object(assetDataCatalogFileSync, "log_action")
    mocker.patch.object(assetDataCatalogFileSync, "current_audit_context", return_value=MagicMock(event={}))
    seed_data_catalog_asset(pendingWholeAssetRunId="0a1b2c3d" * 4, pendingWholeAssetReason="coalesced",
                            pendingSince="2026-11-07T09:59:00Z", plannedAt="2026-11-07T09:59:30Z",
                            singleFileWindowStart=1794045590, singleFileWindowCount=20)
    v = put_object("a1/late.csv", b"x", UPLOAD_STAMP)
    invoke_file_sync([s3_event("ObjectCreated:Put", "a1/late.csv", v)])
    assert [c.kwargs["details"]["operation"] for c in audit.call_args_list] == ["launch"]
    assert [m["relativeFileKey"] for m in sent_messages()] == ["/late.csv"]


def test_h2_missing_prune_name_fails_only_the_removal_record(data_catalog_env, monkeypatch):
    monkeypatch.delenv("ASSET_DATA_CATALOG_PRUNE_FUNCTION_NAME", raising=False)
    put_object("a1/gone.csv", b"x", UPLOAD_STAMP)
    marker = archive_object("a1/gone.csv")
    v = put_object("a1/new.csv", b"x", UPLOAD_STAMP)
    out = invoke_file_sync([s3_event("ObjectCreated:Put", "a1/new.csv", v),
                            s3_event("ObjectRemoved:DeleteMarkerCreated", "a1/gone.csv", marker)])
    assert out["batchItemFailures"] == [{"itemIdentifier": "m1"}]
    assert [m["relativeFileKey"] for m in sent_messages()] == ["/new.csv"]


def test_h2_a_batch_of_plain_uploads_needs_no_prune_name(data_catalog_env, monkeypatch):
    monkeypatch.delenv("ASSET_DATA_CATALOG_PRUNE_FUNCTION_NAME", raising=False)
    v = put_object("a1/new.csv", b"x", UPLOAD_STAMP)
    assert invoke_file_sync([s3_event("ObjectCreated:Put", "a1/new.csv", v)])["batchItemFailures"] == []


def test_m1_a_removal_yields_to_a_restore_that_landed_after_it_was_routed(data_catalog_env, prune_stub, mocker):
    v = put_object("a1/x.csv", b"x", UPLOAD_STAMP)
    seed_file_record("/x.csv", v)
    marker = archive_object("a1/x.csv")
    real = assetDataCatalogFileSync.route_s3

    def route_then_restore(record, ctx):
        decision = real(record, ctx)
        restore_object("a1/x.csv", marker)          # the unarchive lands between routing and applying
        return decision

    mocker.patch.object(assetDataCatalogFileSync, "route_s3", route_then_restore)
    out = invoke_file_sync([s3_event("ObjectRemoved:DeleteMarkerCreated", "a1/x.csv", marker)])
    assert out["batchItemFailures"] == [] and prune_stub.payloads == []
    from backend.tests.handlers.addon.assetDataCatalog import dataCatalogSubscriberHarness as h
    rows = h.ENV.state_table.query(
        KeyConditionExpression=__import__("boto3").dynamodb.conditions.Key("databaseId:assetId").eq("db1:a1")
        & __import__("boto3").dynamodb.conditions.Key("recordKey").begins_with("FILE#"))["Items"]
    assert [r["state"] for r in rows] == ["current"]


def test_m2_events_of_one_batch_run_in_event_time_order(data_catalog_env, mocker):
    v = put_object("a1/x.csv", b"x", UPLOAD_STAMP)
    marker = archive_object("a1/x.csv")
    spy = mocker.spy(assetDataCatalogFileSync, "route_s3")
    invoke_file_sync([s3_event("ObjectRemoved:DeleteMarkerCreated", "a1/x.csv", marker,
                               event_time="2026-11-07T10:00:05.000Z"),
                      s3_event("ObjectCreated:Put", "a1/x.csv", v, event_time="2026-11-07T10:00:01.000Z")])
    assert [c.args[0]["eventTime"] for c in spy.call_args_list] == ["2026-11-07T10:00:01.000Z",
                                                                    "2026-11-07T10:00:05.000Z"]


def test_m3_a_redelivered_message_adds_no_burst_weight_twice(data_catalog_env):
    v = put_object("a1/o1.csv", b"x", stamp("workflowExecution", "wf-other"))
    event = file_sync_event([s3_event("ObjectCreated:Put", "a1/o1.csv", v)])
    deliver(event)
    assert asset_record()["singleFileWindowCount"] == 20
    deliver(event)                                   # the same message again
    assert asset_record()["singleFileWindowCount"] == 20
    assert [m["reason"] for m in sent_messages() if m["relativeFileKey"] == "/"] == []
    deliver(file_sync_event([s3_event("ObjectCreated:Put", "a1/o1.csv", v)]))      # a new message counts
    assert asset_record()["singleFileWindowCount"] == 40


def test_m4_a_record_bucket_sync_bound_to_an_asset_that_is_not_visible_yet_is_tried_again(data_catalog_env):
    v = put_object("zz/x.csv", b"x", UPLOAD_STAMP)
    out = invoke_file_sync([s3_event("ObjectCreated:Put", "zz/x.csv", v, binding=binding(asset_id="zz"))])
    assert out["batchItemFailures"] == [{"itemIdentifier": "m0"}] and sent_messages() == []
    out = invoke_file_sync([s3_event("ObjectCreated:Put", "zz/x.csv", v)])         # no binding: nothing claims it
    assert out["batchItemFailures"] == []


def test_l2_a_key_with_endless_delete_marker_pages_fails_instead_of_looping():
    s3 = MagicMock()
    s3.list_object_versions.return_value = {"DeleteMarkers": [{"Key": "k", "VersionId": "m", "IsLatest": False}],
                                            "IsTruncated": True, "NextKeyMarker": "k", "NextVersionIdMarker": "m"}
    with pytest.raises(KeyHistoryTooLongError):
        classify_key_truth(s3, "vams-assets", "k")
    assert s3.list_object_versions.call_count == dataCatalogFileRouting.MAX_VERSION_LIST_PAGES
