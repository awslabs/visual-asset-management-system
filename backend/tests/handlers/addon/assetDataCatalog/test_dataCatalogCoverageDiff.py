# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Asset Data Catalog coverage diff."""

from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from backend.backend.common.addonConstants import SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID
from backend.backend.handlers.addon.assetDataCatalog import (  # noqa: F401 - imported at collection, before fixtures
    dataCatalogCoverageDiff, dataCatalogFileRouting, dataCatalogLaunches, dataCatalogState)
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogCoverageDiff import (
    CoverageContext, CoverageListingTooLargeError, CoverageResult, SourceDiff, diff_source_files, part_source_keys,
    run_coverage_diff)
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogFileRouting import skip_reason_for_key
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogKeys import source_key
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogLaunches import build_launch_message
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogKeys import single_file_run_id
from backend.tests.handlers.addon.assetDataCatalog import dataCatalogSubscriberHarness as h
from backend.tests.handlers.addon.assetDataCatalog.dataCatalogSubscriberHarness import (
    UPLOAD_STAMP, archive_object, asset_record, launch_ctx, put_object, seed_data_catalog_asset, seed_file_record,
    seed_registration, seed_table_record, sent_messages, stamp)

pytestmark = pytest.mark.unit

CATALOG_STAMP = stamp("workflowExecution", SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID)
SKIPPED = CoverageResult("skipped", 0, False, 0, 0, [], False)
ROW = {"relativeFileKey": "/a.csv", "versionId": "v1", "state": "current", "tableNames": ["t"],
       "sourceSize": 10, "sourceETag": '"e1"', "sourceLastModified": "2026-11-07T10:00:00Z"}
LISTED = {"Key": "/a.csv", "Size": 10, "ETag": '"e1"', "LastModified": "2026-11-07T10:00:00Z"}


@pytest.fixture
def diff_env(data_catalog_env, prune_stub):
    env = data_catalog_env

    def coverage_ctx():
        return CoverageContext(env.s3, env.state_table, env.asset_table, env.bucket_table, MagicMock(),
                               "assetDataCatalogPrune", launch_ctx())

    ctx = coverage_ctx()
    ctx.coverage_ctx = coverage_ctx
    ctx.prune_stub = prune_stub
    return ctx


def prune_payloads(diff_env):
    return diff_env.prune_stub.payloads


def file_rows(relative_key, db="db1", asset="a1"):
    prefix = dataCatalogState.partition_key(db, asset)
    from boto3.dynamodb.conditions import Key
    items = h.ENV.state_table.query(
        KeyConditionExpression=Key("databaseId:assetId").eq(prefix) & Key("recordKey").begins_with(
            _file_prefix(relative_key)))["Items"]
    return items


def _file_prefix(relative_key):
    from backend.backend.handlers.addon.assetDataCatalog.dataCatalogKeys import file_record_prefix
    return file_record_prefix(relative_key)


def seed_listed_file(relative_key, version_id, table_names=("t",)):
    """The object, then a ``current`` FILE# row whose hints equal its listing."""
    key = "a1" + relative_key
    put_object(key, b"x", UPLOAD_STAMP)
    item = h.ENV.s3.list_objects_v2(Bucket=h.BUCKET, Prefix=key)["Contents"][0]
    seed_file_record(relative_key, version_id, table_names=table_names, hints={
        "sourceSize": item["Size"], "sourceETag": item["ETag"],
        "sourceLastModified": item["LastModified"].strftime("%Y-%m-%dT%H:%M:%SZ")})


def seed_consistent_asset():
    folder = seed_table_record("t", "aaaaaaaaaaaa")
    seed_table_record("file_index", "bbbbbbbbbbbb")
    for path in ("/a.csv", "/b.csv"):
        seed_listed_file(path, "v" + path[1], ("t",))
        put_object(f"{folder}part-{source_key(path)}-00000.parquet", b"p", CATALOG_STAMP)
    put_object("a1/.vams-catalog/tables/file_index/bbbbbbbbbbbb/part-all-00000.parquet", b"p", CATALOG_STAMP)


def set_coverage_check_due():
    h.ENV.state_table.update_item(
        Key=dataCatalogState.catalog_state_key("db1", "a1", dataCatalogState.ASSET_RECORD_KEY),
        UpdateExpression="SET coverageCheckDue = :t", ExpressionAttributeValues={":t": True})


# --------------------------------------------------------------------------------------------------------------
# The pure comparison
# --------------------------------------------------------------------------------------------------------------


def _batched_files(mocker):
    """The (path, version) of every upload the diff hands to ``launch_single_file``: the files it decided to launch,
    which the batched run then catalogues together."""
    calls = []
    real = dataCatalogCoverageDiff.launch_single_file

    def record(ctx, database_id, asset_id, path, version_id, reason, event_time):
        if reason == "upload":
            calls.append((path, version_id))
        return real(ctx, database_id, asset_id, path, version_id, reason, event_time=event_time)
    mocker.patch.object(dataCatalogCoverageDiff, "launch_single_file", side_effect=record)
    return calls

def test_equal_hints_mean_unchanged():
    assert diff_source_files([LISTED], [ROW]) == SourceDiff(changed=[], removed=[])
    same_second = {**LISTED, "LastModified": datetime(2026, 11, 7, 10, tzinfo=timezone.utc)}
    assert diff_source_files([same_second], [ROW]) == SourceDiff(changed=[], removed=[])


@pytest.mark.parametrize("field,value", [("Size", 11), ("ETag", '"e2"'), ("LastModified", "2026-11-07T10:00:01Z")])
def test_any_hint_difference_is_a_change(field, value):
    assert diff_source_files([{**LISTED, field: value}], [ROW]) == SourceDiff(changed=["/a.csv"], removed=[])


def test_missing_row_is_a_change_and_row_without_live_key_is_removed():
    listed = [{**LISTED, "Key": "/z.csv"}, {**LISTED, "Key": "/b.csv"}]
    assert diff_source_files(listed, [ROW]) == SourceDiff(changed=["/b.csv", "/z.csv"], removed=["/a.csv"])


def test_a_row_without_hints_is_a_change():
    assert diff_source_files([LISTED], [{"relativeFileKey": "/a.csv", "state": "current"}]).changed == ["/a.csv"]


def test_part_source_keys_reads_only_part_names():
    assert part_source_keys(["x/part-abc123-00000.parquet", "x/part-abc123-00001.parquet", "x/part-all-00000.parquet",
                             "x/readme.txt", "x/part--00000.parquet", "x/part-abc-xyz.parquet"]) == {"abc123", "all"}


# --------------------------------------------------------------------------------------------------------------
# The diff against the moto world
# --------------------------------------------------------------------------------------------------------------

def test_changes_join_the_assets_batched_run(diff_env, mocker):
    v = put_object("a1/a.csv", b"new", UPLOAD_STAMP)
    seed_file_record("/a.csv", "v0", hints={"sourceSize": 1, "sourceETag": '"old"',
                                            "sourceLastModified": "2026-11-06T10:00:00Z"})
    files = _batched_files(mocker)
    result = run_coverage_diff(diff_env, "db1", "a1", "a1/")
    assert files == [("/a.csv", v)]
    assert sent_messages() == [build_launch_message("db1", "a1", "/", "", asset_record()["pendingWholeAssetRunId"],
                                                    "coalesced")]
    assert (result.outcome, result.launched, result.coalesced) == ("ran", 1, True)


def test_changes_above_threshold_record_one_coalesced_run(diff_env, mocker):
    spy = mocker.spy(dataCatalogCoverageDiff.dataCatalogState, "send_whole_asset_run")
    for i in range(21):
        put_object(f"a1/f{i:02d}.csv", b"x", UPLOAD_STAMP)
    result = run_coverage_diff(diff_env, "db1", "a1", "a1/")
    assert spy.call_count == 1 and spy.call_args.args[5] == "coalesced"
    assert (result.coalesced, result.launched) == (True, 0)
    assert [(m["relativeFileKey"], m["reason"]) for m in sent_messages()] == [("/", "coalesced")]


def test_twenty_changes_launch_each_file_in_one_batched_run(diff_env):
    for i in range(20):
        put_object(f"a1/f{i:02d}.csv", b"x", UPLOAD_STAMP)
    result = run_coverage_diff(diff_env, "db1", "a1", "a1/")
    # Each changed file is launched by joining the asset's one batched run.
    assert (result.launched, result.coalesced) == (20, True)
    assert [m["relativeFileKey"] for m in sent_messages()] == ["/"]


def test_a_coalesced_run_that_was_absorbed_after_planning_asks_for_another_diff(diff_env):
    seed_data_catalog_asset(pendingWholeAssetRunId="0a1b2c3d" * 4, pendingWholeAssetReason="reconcile",
                            pendingSince="2026-11-07T09:59:00Z", plannedAt="2026-11-07T09:59:30Z")
    for i in range(21):
        put_object(f"a1/f{i:02d}.csv", b"x", UPLOAD_STAMP)
    run_coverage_diff(diff_env, "db1", "a1", "a1/")
    # Per-asset micro-batching: the pending run has listed the asset, so the files become the asset's next run (sent
    # now, started by the launcher once the pending run is over); no second diff is needed for them.
    record = asset_record()
    assert record.get("coverageCheckDue") is not True and record["nextWholeAssetReason"] == "coalesced"
    assert [(m["relativeFileKey"], m["runId"]) for m in sent_messages()] == [("/", record["nextWholeAssetRunId"])]


def test_removed_keys_update_rows_by_truth_and_invoke_prune(diff_env):
    put_object("a1/arch.csv", b"x", UPLOAD_STAMP)
    archive_object("a1/arch.csv")                                         # ARCHIVED
    seed_file_record("/arch.csv", "v1")
    seed_file_record("/gone.csv", "v1")                                   # GONE: no object
    result = run_coverage_diff(diff_env, "db1", "a1", "a1/")
    assert file_rows("/arch.csv")[0]["state"] == "archived" and file_rows("/gone.csv") == []
    assert prune_payloads(diff_env) == [{"operation": "removeFiles", "databaseId": "db1", "assetId": "a1",
                                         "relativeFileKeys": ["/arch.csv", "/gone.csv"], "tableNames": [],
                                         "generationSeen": 4}]
    assert result.removed == 2


def test_a_row_whose_object_is_live_but_not_listed_is_not_removed(diff_env):
    seed_data_catalog_asset(asset="n1", root_key="a1/sub/")               # another asset stored inside a1's folder
    put_object("a1/sub/x.csv", b"x", UPLOAD_STAMP)
    seed_file_record("/sub/x.csv", "v1")
    result = run_coverage_diff(diff_env, "db1", "a1", "a1/")
    assert result.removed == 0 and prune_payloads(diff_env) == [] and len(file_rows("/sub/x.csv")) == 1


def test_removals_are_bounded_per_diff_and_ask_for_the_next(diff_env, monkeypatch):
    monkeypatch.setattr(dataCatalogCoverageDiff, "MAX_REMOVALS_PER_DIFF", 2)
    for name in ("a", "b", "c"):
        seed_file_record(f"/{name}.csv", "v1")
    result = run_coverage_diff(diff_env, "db1", "a1", "a1/")
    assert result.removed == 2 and prune_payloads(diff_env)[0]["relativeFileKeys"] == ["/a.csv", "/b.csv"]
    assert asset_record()["coverageCheckDue"] is True
    run_coverage_diff(diff_env, "db1", "a1", "a1/")
    assert file_rows("/c.csv") == []


def test_row_with_no_part_launches_a_catalog_edit_repair(diff_env):
    folder = seed_table_record("t", "aaaaaaaaaaaa")
    seed_listed_file("/a.csv", "va", ("t",))
    seed_listed_file("/b.csv", "vb", ("t",))                              # hints equal the object
    put_object(f"{folder}part-{source_key('/a.csv')}-00000.parquet", b"p", CATALOG_STAMP)
    result = run_coverage_diff(diff_env, "db1", "a1", "a1/")
    assert sent_messages() == [build_launch_message("db1", "a1", "/b.csv", "vb",
                                                    single_file_run_id("db1", "a1", "/b.csv", "vb"), "catalogEdit")]
    assert result.repairs == 1


def test_part_without_a_current_row_invokes_prune_with_no_keys(diff_env):
    folder = seed_table_record("t", "aaaaaaaaaaaa")
    put_object(f"{folder}part-{source_key('/x.csv')}-00000.parquet", b"p", CATALOG_STAMP)   # no FILE# row
    result = run_coverage_diff(diff_env, "db1", "a1", "a1/")
    assert prune_payloads(diff_env) == [{"operation": "removeFiles", "databaseId": "db1", "assetId": "a1",
                                         "relativeFileKeys": [], "tableNames": ["t"], "generationSeen": 4}]
    assert result.orphan_part_tables == ["t"]


def test_missing_file_index_part_invokes_restore_file_index(diff_env):
    seed_table_record("file_index", "bbbbbbbbbbbb")                       # the folder holds no part-all-00000.parquet
    result = run_coverage_diff(diff_env, "db1", "a1", "a1/")
    assert prune_payloads(diff_env) == [{"operation": "restoreFileIndex", "databaseId": "db1", "assetId": "a1"}]
    assert result.restored_file_index is True


def test_a_user_provided_table_is_not_part_checked(diff_env):
    seed_table_record("byo", None, source="catalog")
    seed_file_record("/.vams-catalog/tables/byo/f.parquet", "v1", table_names=("byo",))
    put_object("a1/.vams-catalog/tables/byo/f.parquet", b"x", UPLOAD_STAMP)
    result = run_coverage_diff(diff_env, "db1", "a1", "a1/")
    assert result.repairs == 0 and result.orphan_part_tables == []


def test_parts_deleted_with_their_rows_produce_no_difference(diff_env):
    seed_consistent_asset()                                               # every listed file has its row and its parts
    assert run_coverage_diff(diff_env, "db1", "a1", "a1/") == CoverageResult("ran", 0, False, 0, 0, [], False)
    assert prune_payloads(diff_env) == [] and sent_messages() == []


def test_coverage_flag_cleared_before_listing_so_a_concurrent_set_survives(diff_env, mocker):
    seed_data_catalog_asset(coverageCheckDue=True)
    run_coverage_diff(diff_env, "db1", "a1", "a1/")
    assert "coverageCheckDue" not in asset_record()                       # control: the diff clears it
    seed_data_catalog_asset(coverageCheckDue=True)
    real = diff_env.s3_client.list_objects_v2

    def set_during_listing(**kwargs):
        set_coverage_check_due()
        return real(**kwargs)

    mocker.patch.object(diff_env.s3_client, "list_objects_v2", side_effect=set_during_listing)
    run_coverage_diff(diff_env, "db1", "a1", "a1/")
    assert asset_record()["coverageCheckDue"] is True


def test_a_failed_diff_sets_the_flag_again(diff_env, mocker):
    seed_data_catalog_asset(coverageCheckDue=True)
    mocker.patch.object(diff_env.s3_client, "list_objects_v2", side_effect=RuntimeError("boom"))
    with pytest.raises(RuntimeError):
        run_coverage_diff(diff_env, "db1", "a1", "a1/")
    assert asset_record()["coverageCheckDue"] is True


def test_a_failed_diff_does_not_invent_the_flag(diff_env, mocker):
    mocker.patch.object(diff_env.s3_client, "list_objects_v2", side_effect=RuntimeError("boom"))
    with pytest.raises(RuntimeError):
        run_coverage_diff(diff_env, "db1", "a1", "a1/")
    assert "coverageCheckDue" not in asset_record()


def test_a_listing_past_the_page_bound_raises_and_acts_on_nothing(diff_env, monkeypatch):
    monkeypatch.setattr(dataCatalogCoverageDiff, "MAX_LIST_PAGES", 2)
    seed_file_record("/gone.csv", "v1")
    for i in range(3):
        put_object(f"a1/f{i}.csv", b"x", UPLOAD_STAMP)
    real = diff_env.s3_client.list_objects_v2
    monkeypatch.setattr(diff_env.s3_client, "list_objects_v2", lambda **kw: real(**{**kw, "MaxKeys": 1}))
    with pytest.raises(CoverageListingTooLargeError):
        run_coverage_diff(diff_env, "db1", "a1", "a1/")
    assert len(file_rows("/gone.csv")) == 1 and prune_payloads(diff_env) == [] and sent_messages() == []


def test_listing_runs_under_the_asset_root_it_is_given(diff_env, mocker):
    seed_data_catalog_asset(root_key="data/a1/")
    v = put_object("data/a1/x.csv", b"x", UPLOAD_STAMP)
    put_object("a1/y.csv", b"y", UPLOAD_STAMP)
    listing = mocker.spy(diff_env.s3_client, "list_objects_v2")
    files = _batched_files(mocker)
    run_coverage_diff(diff_env, "db1", "a1", "data/a1/")
    assert {c.kwargs["Prefix"] for c in listing.call_args_list} >= {"data/a1/"}
    assert "a1/" not in {c.kwargs["Prefix"] for c in listing.call_args_list}   # nothing built from the asset id
    assert files == [("/x.csv", v)]


def test_keys_of_an_asset_nested_in_the_location_are_left_out(diff_env, mocker):
    seed_data_catalog_asset(asset="n1", root_key="a1/sub/")               # another asset stored inside a1's folder
    put_object("a1/sub/x.csv", b"x", UPLOAD_STAMP)
    v = put_object("a1/own.csv", b"y", UPLOAD_STAMP)
    files = _batched_files(mocker)
    result = run_coverage_diff(diff_env, "db1", "a1", "a1/")
    assert files == [("/own.csv", v)]
    assert [(m["assetId"], m["relativeFileKey"]) for m in sent_messages()] == [("a1", "/")]
    assert (result.launched, result.removed) == (1, 0) and prune_payloads(diff_env) == []


def test_empty_segment_paths_are_neither_launched_nor_pruned(diff_env, mocker):
    put_object("a1//x.csv", b"x", UPLOAD_STAMP)
    v = put_object("a1/x.csv", b"y", UPLOAD_STAMP)
    files = _batched_files(mocker)
    result = run_coverage_diff(diff_env, "db1", "a1", "a1/")
    assert files == [("/x.csv", v)]
    assert (result.launched, result.removed) == (1, 0) and prune_payloads(diff_env) == []


def test_staged_upload_under_a_root_that_is_the_bucket_area_is_left_out(diff_env, mocker):
    registration = seed_registration("b6", base_prefix="p/")
    seed_data_catalog_asset(asset="w1", bucket_id="b6", root_key="p/")    # the asset's folder is the registration's area
    put_object("p/temp-uploads/0123456789ab/p/data/x.csv", b"x", stamp("upload", asset_id="w1"))
    v = put_object("p/data/x.csv", b"x", stamp("upload", asset_id="w1"))
    assert skip_reason_for_key("p/temp-uploads/0123456789ab/p/data/x.csv", registration) == "reservedSegment"
    files = _batched_files(mocker)
    run_coverage_diff(diff_env, "db1", "w1", "p/")
    assert files == [("/data/x.csv", v)]
    assert [(m["assetId"], m["relativeFileKey"]) for m in sent_messages()] == [("w1", "/")]


@pytest.mark.parametrize("attributes", [{"retired": True}, {"source": "runtime", "status": "disabled"}])
def test_diff_is_skipped_while_the_registration_is_not_active(diff_env, mocker, attributes):
    seed_registration("b1", **attributes)
    put_object("a1/a.csv", b"x", UPLOAD_STAMP)
    seed_file_record("/gone.csv", "v1")                                   # neither launched nor removed
    listing = mocker.spy(diff_env.s3_client, "list_objects_v2")
    assert run_coverage_diff(diff_env, "db1", "a1", "a1/") == CoverageResult("bucketNotConnected", 0, False, 0, 0,
                                                                             [], False)
    assert listing.call_count == 0 and sent_messages() == [] and prune_payloads(diff_env) == []


def test_a_registration_row_that_is_missing_is_not_connected(diff_env):
    seed_data_catalog_asset(bucket_id="nope")
    assert run_coverage_diff(diff_env, "db1", "a1", "a1/").outcome == "bucketNotConnected"


def test_listing_excludes_previews_reserved_segments_markers_and_pipeline_catalog(diff_env, mocker):
    seed_table_record("t", "aaaaaaaaaaaa")
    seed_table_record("byo", None, source="catalog")
    for key in ("a1/x.previewFile.png", "a1/preview/p.png", "a1/folder/", "a1/.vams-catalog/schema.json",
                "a1/.vams-catalog/tables/t/aaaaaaaaaaaa/part-x-00000.parquet", "a1/.vams-catalog/tables/byo/f.parquet",
                "a1/data.csv"):
        put_object(key, b"x", UPLOAD_STAMP)
    files = _batched_files(mocker)
    run_coverage_diff(diff_env, "db1", "a1", "a1/")
    assert sorted(path for path, _version in files) == ["/.vams-catalog/tables/byo/f.parquet", "/data.csv"]


@pytest.mark.parametrize("capabilities,state", [(("dataCatalogued",), "deregistering"),
                                                (("dataCatalogued",), "deregistered"),
                                                (("dataCatalogued",), None), ((), "enabled")])
def test_diff_skipped_unless_state_is_enabling_or_enabled(diff_env, mocker, capabilities, state):
    seed_data_catalog_asset(capabilities=capabilities, state=state)
    listing = mocker.spy(diff_env.s3_client, "list_objects_v2")
    assert run_coverage_diff(diff_env, "db1", "a1", "a1/") == SKIPPED and listing.call_count == 0


def test_diff_runs_while_enabling(diff_env):                              # control for the skipped cases
    seed_data_catalog_asset(state="enabling")
    assert run_coverage_diff(diff_env, "db1", "a1", "a1/").outcome == "ran"


def test_diff_is_skipped_for_an_archived_asset(diff_env):
    h.archive_asset_row("db1", "a1")
    assert run_coverage_diff(diff_env, "db1", "a1", "a1/") == SKIPPED


def test_the_module_names_no_add_on_or_capability_in_core_and_composes_no_key_from_a_prefix():
    import inspect
    source = inspect.getsource(dataCatalogCoverageDiff)
    assert "baseAssetsPrefix" not in source.replace("``baseAssetsPrefix``", "")
    assert "delete_object" not in source                                  # nothing here deletes an S3 object


def test_the_diff_clears_the_dead_letter_time_with_the_flag(diff_env):
    """The launcher's ``launchDeadLetteredAt`` goes when the diff answers it."""
    seed_data_catalog_asset(coverageCheckDue=True, launchDeadLetteredAt="2026-11-07T09:00:00Z")
    run_coverage_diff(diff_env, "db1", "a1", "a1/")
    record = asset_record()
    assert "launchDeadLetteredAt" not in record and "coverageCheckDue" not in record
