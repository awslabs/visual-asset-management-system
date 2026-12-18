# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Throughput fix round 2 (static review 2026-12-18): a launch the launcher drops or rejects releases its waiting
marker (M1), the back-off is really jittered (M3), and an upload for an asset whose record went away is a recorded
skip (L9)."""

import random

import pytest

from backend.backend.handlers.addon.assetDataCatalog import catalogLaunch as cl
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogState as dcs
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogLaunches import launch_single_file
from backend.tests.handlers.addon.assetDataCatalog.dataCatalogSubscriberHarness import (
    UPLOAD_STAMP, asset_record, invoke_file_sync, launch_ctx, put_object, s3_event, seed_data_catalog_asset,
    sent_messages)
from backend.tests.handlers.addon.assetDataCatalog.test_catalogLauncher import (
    BODY, _answer, _load, _record, _result, _run)
from common import bucketRegistrations
from common.workflows import executionLocks as el

pytestmark = pytest.mark.unit

WHOLE = dict(BODY, relativeFileKey="/", versionId="", runId="r2", reason="coalesced")
T0 = "2026-11-07T10:00:00Z"


@pytest.fixture
def launcher(monkeypatch):
    module = _load(monkeypatch)
    module.lambda_client.invoke.return_value = _answer(200)
    return module


def _conditions(launcher):
    return [c.kwargs["ConditionExpression"] for c in launcher.state_table.update_item.call_args_list]


# ---------------------------------------------------------------------------------------------------------------
# M1: a dropped or rejected launch releases its marker
# ---------------------------------------------------------------------------------------------------------------

class TestDropReleasesTheMarker:
    @pytest.mark.parametrize("answer", [
        _answer(409, {"message": bucketRegistrations.BUCKET_NOT_CONNECTED_MESSAGE}),
        _answer(400, {"message": "Workflow is disabled and cannot be executed."}),
    ])
    def test_a_rejected_launch_releases_its_marker_and_marks_the_asset(self, launcher, answer):
        launcher.lambda_client.invoke.return_value = answer
        _run(launcher, _record(body=WHOLE))
        assert _result(launcher) == "rejected"
        released = _conditions(launcher)
        assert len(released) == 3 and "attribute_exists(recordKey)" in released[2]

    def test_an_asset_without_the_capability_releases_its_marker_without_a_coverage_mark(self, launcher):
        launcher.asset_table.get_item.return_value = {"Item": {"databaseId": "db1", "assetId": "ast1"}}
        _run(launcher, _record(body=WHOLE))
        assert _result(launcher) == "dropped"
        launcher.lambda_client.invoke.assert_not_called()
        assert len(_conditions(launcher)) == 2                              # the two marker removals only

    def test_a_dropped_conflict_releases_the_marker(self, monkeypatch):
        module = _load(monkeypatch, LAUNCHER_CONFLICT_POLICY_WHOLE_ASSET="drop")
        module.lambda_client.invoke.return_value = _answer(
            400, {"code": "EXECUTION_LOCK_CONFLICT", "message": el.LOCK_CONFLICT_MESSAGE})
        _run(module, _record(body=WHOLE))
        assert _result(module) == "dropped" and len(_conditions(module)) == 2

    def test_a_copy_of_a_started_run_does_not_release_anything(self, launcher):
        launcher.state_table.get_item.return_value = {"Item": {"recordKey": "ASSET", "openRuns": [
            {"runId": "r2", "executionId": "x", "startedAt": 10 ** 10}]}}
        _run(launcher, _record(body=WHOLE))
        assert _result(launcher) == "dropped" and _conditions(launcher) == []


def test_after_a_rejected_launch_the_next_upload_starts_a_new_run(data_catalog_env):
    """Before the fix the stamped marker absorbed every later upload for up to LAUNCH_MAX_LIFETIME_SECONDS."""
    seed_data_catalog_asset(pendingWholeAssetRunId="r1", pendingWholeAssetReason="coalesced", pendingSince=T0,
                            pendingLaunchSentAt=T0)
    ctx = launch_ctx()
    dcs.release_launch_marker(ctx.state_table, "db1", "a1", "r1", T0, mark_coverage=True)
    assert launch_single_file(ctx, "db1", "a1", "/x.csv", "v1", "upload", event_time=T0) == "coalesced"
    record = asset_record()
    assert record["pendingWholeAssetRunId"] != "r1" and record["coverageCheckDue"] is True
    assert [m["runId"] for m in sent_messages()] == [record["pendingWholeAssetRunId"]]


# ---------------------------------------------------------------------------------------------------------------
# M3: the back-off is jittered
# ---------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("attempt, ceiling", [(0, 30), (1, 60), (2, 120), (10, 120)])
def test_backoff_delay_varies_between_half_and_all_of_its_ceiling(attempt, ceiling):
    random.seed(2530)
    delays = [cl.backoff_delay(attempt) for _ in range(200)]
    assert min(delays) >= ceiling // 2 and max(delays) <= ceiling
    assert len(set(delays)) > ceiling // 4                                 # spread, not one fixed value
    assert min(delays) < ceiling * 0.6 and max(delays) > ceiling * 0.9      # both ends of the range are reached


# ---------------------------------------------------------------------------------------------------------------
# L9: an upload for an asset whose record is gone
# ---------------------------------------------------------------------------------------------------------------

def test_an_upload_for_a_deleted_record_is_a_recorded_skip(data_catalog_env, mocker):
    mocker.patch.object(dcs, "request_whole_asset_run", side_effect=dcs.CatalogRecordMissingError("db1:a1"))
    out = invoke_file_sync([s3_event("ObjectCreated:Put", "a1/x.csv", put_object("a1/x.csv", b"x", UPLOAD_STAMP))])
    assert out.get("batchItemFailures", []) == [] and sent_messages() == []


def test_launch_single_file_answers_record_missing(data_catalog_env, mocker):
    mocker.patch.object(dcs, "request_whole_asset_run", side_effect=dcs.CatalogRecordMissingError("db1:a1"))
    assert launch_single_file(launch_ctx(), "db1", "a1", "/x.csv", "v1", "upload", event_time=T0) == "recordMissing"


# ---------------------------------------------------------------------------------------------------------------
# M2: the self-write skip is in the subscriber, record by record (fail open)
# ---------------------------------------------------------------------------------------------------------------

WRITER = "AWS:AROACOMMIT:commit-fn"


def _with_principal(record, principal):
    return dict(record, userIdentity={"principalId": principal})


@pytest.fixture
def writers(monkeypatch):
    from backend.backend.handlers.addon.assetDataCatalog import assetDataCatalogFileSync as fs
    monkeypatch.setattr(fs, "SELF_WRITER_PRINCIPALS", frozenset({WRITER, "AWS:AROAPRUNE:prune-fn"}))
    return fs


def test_the_six_shapes_in_one_message_route_every_record_not_proven_a_self_write(data_catalog_env, writers, mocker):
    route = mocker.spy(writers, "route_s3")
    self_write = _with_principal(s3_event("ObjectCreated:Put", "a1/catalog/tables/t/r1/part-x-00000.parquet", "v1"),
                                 WRITER)
    user_write = _with_principal(s3_event("ObjectCreated:Put", "a1/data/x.csv",
                                          put_object("a1/data/x.csv", b"x", UPLOAD_STAMP)), "AWS:AROAUSER:alice")
    removal = _with_principal(s3_event("ObjectRemoved:Delete", "a1/catalog/tables/t/r0/part-x-00000.parquet", "v0"),
                              "AWS:AROAPRUNE:prune-fn")
    schema = _with_principal(s3_event("ObjectCreated:Put", "a1/catalog/schema.json", "v2"), WRITER)
    no_principal = s3_event("ObjectCreated:Put", "a1/data/y.csv", put_object("a1/data/y.csv", b"y", UPLOAD_STAMP))
    invoke_file_sync([self_write, user_write, removal, schema, no_principal], records_per_message=5)
    routed = sorted(call.args[0]["s3"]["object"]["key"] for call in route.call_args_list)
    assert routed == sorted(r["s3"]["object"]["key"] for r in (user_write, removal, schema, no_principal))


def test_a_user_write_under_the_catalog_tables_folder_is_routed_not_skipped(data_catalog_env, writers, mocker):
    """A principal that is not one of the writer roles, writing under catalog/tables/, is not a self-write:
    the same key a writer would have written is routed when anyone else wrote it."""
    route = mocker.spy(writers, "route_s3")
    key = "a1/catalog/tables/t/r1/part-x-00000.parquet"
    user_write = _with_principal(s3_event("ObjectCreated:Put", key, "v1"), "AWS:AROAUSER:alice")
    other_role_same_shape = _with_principal(s3_event("ObjectCreated:Put", key, "v2"), "AWS:AROAPRUNE:prune-fn-other")
    invoke_file_sync([user_write, other_role_same_shape], records_per_message=2)
    assert route.call_count == 2
    assert [call.args[0]["userIdentity"]["principalId"] for call in route.call_args_list] == [
        "AWS:AROAUSER:alice", "AWS:AROAPRUNE:prune-fn-other"]
    assert writers.is_early_self_write(user_write) is False
    assert writers.is_early_self_write(_with_principal(user_write, WRITER)) is True


def test_a_message_of_self_writes_alone_reads_nothing(data_catalog_env, writers, mocker):
    route = mocker.spy(writers, "route_s3")
    head = mocker.spy(launch_ctx().state_table, "get_item")
    invoke_file_sync([_with_principal(s3_event("ObjectCreated:Put", f"a1/catalog/tables/t/r1/part-{i}.parquet", "v"),
                                      WRITER) for i in range(3)], records_per_message=3)
    assert route.call_count == 0 and head.call_count == 0 and sent_messages() == []


def test_without_principals_nothing_is_skipped_early(data_catalog_env, mocker):
    from backend.backend.handlers.addon.assetDataCatalog import assetDataCatalogFileSync as fs
    mocker.patch.object(fs, "SELF_WRITER_PRINCIPALS", frozenset())
    route = mocker.spy(fs, "route_s3")
    invoke_file_sync([_with_principal(s3_event("ObjectCreated:Put", "a1/catalog/tables/t/r1/p.parquet", "v"), WRITER)])
    assert route.call_count == 1
