# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Loop guards of the file subscriber: the catalog's own writes under ``.vams-catalog/`` never start a run,
metadata and attribute changes never launch, and an asset archive's fan-out requests no whole-asset run."""

import ast
import importlib
import json
import pathlib

import boto3
import pytest
from botocore.stub import Stubber
from unittest.mock import MagicMock

from backend.backend.common.addonConstants import SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID
from backend.backend.common.s3MetadataKeys import VAMS_CHANGE_SOURCE_RESTORE_VALUES
from backend.backend.common.s3PathPatterns import RESERVED_S3_PREFIX_FOLDERS
from backend.backend.common.workflows.workflowProvenance import build_workflow_provenance_metadata
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogFileRouting import (
    Ignore, MarkCoverageCheckDue, is_catalog_self_write)
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogKeys import schema_hash, source_key
from backend.tests.handlers.addon.assetDataCatalog import dataCatalogSubscriberHarness as h
from backend.tests.handlers.addon.assetDataCatalog.dataCatalogSubscriberHarness import (
    UPLOAD_STAMP, archive_asset_row, archive_object, binding, delete_object_version, invoke_file_sync,
    put_object, route, s3_event, seed_data_catalog_asset, seed_file_record, seed_table_record, sent_messages, stamp,
    stream_message)

pytestmark = pytest.mark.unit

BACKEND = pathlib.Path(__file__).resolve().parents[4]

@pytest.mark.parametrize("segment", sorted(RESERVED_S3_PREFIX_FOLDERS))
def test_lg1_reserved_segment_skipped_without_s3_calls(data_catalog_env, segment):
    s3 = boto3.client("s3"); Stubber(s3).activate()                    # any S3 call raises
    assert route(s3_event("ObjectCreated:Put", f"a1/{segment}/x.csv", "v1"), s3_client=s3).actions == [
        Ignore("pathSkip")]
@pytest.mark.parametrize("key", ["temp-uploads/0123456789ab/a1/data/x.csv",        # a staged upload, prefix "/"
                                 "p/temp-uploads/0123456789ab/p/a1/data/x.csv"])   # and under the prefix "p/"
def test_lg1_staged_upload_skipped_without_s3_or_dynamodb_calls(data_catalog_env, key):
    s3 = boto3.client("s3"); Stubber(s3).activate()                    # any S3 call raises
    tables = {name: MagicMock(name=name) for name in ("asset_table", "bucket_table", "state_table")}
    assert route(s3_event("ObjectCreated:Put", key, "v1"), s3_client=s3, **tables).actions == [Ignore("pathSkip")]
    assert [t.mock_calls for t in tables.values()] == [[], [], []]     # the staged object carries a1's stamp
@pytest.mark.parametrize("key", ["a1/x.previewFile.png", "a1/data/", "a1/run/init/"])
def test_lg1_preview_and_folder_marker_skipped(data_catalog_env, key):
    assert route(s3_event("ObjectCreated:Put", key, "v1")).actions == [Ignore("pathSkip")]
@pytest.mark.parametrize("md,expected", [
    (stamp("workflowExecution", SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID), "ignore"),
    (stamp("workflowExecution", "wf-other"), "launch"), (stamp("workflowExecution", ""), "launch"),
    (stamp("upload", SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID), "launch")])
def test_lg2_skips_only_the_catalog_workflow_stamp(data_catalog_env, md, expected):
    d = route(s3_event("ObjectCreated:Put", "a1/x.csv", put_object("a1/x.csv", b"x", md)))
    if expected == "ignore":
        assert d.actions == [Ignore("catalogSelfWrite")]
    else:
        assert [(type(x).__name__, x.reason) for x in d.actions] == [("LaunchSingleFile", "upload")]
def test_lg2_never_calls_chaining_allows_trigger(data_catalog_env, mocker):
    for name in ("common.workflows.triggerMatching", "backend.backend.common.workflows.triggerMatching"):
        mocker.patch.object(importlib.import_module(name), "chaining_allows_trigger",
                            side_effect=AssertionError("must not be called"))
    # fileUnarchive routes through the launch rule; chaining_allows_trigger would return False for it (triggerMatching.py:83-84 @CUR)
    v = put_object("a1/x.csv", b"x", stamp("fileUnarchive"))
    [a] = route(s3_event("ObjectCreated:Put", "a1/x.csv", v)).actions
    assert (a.reason, a.version_id) == ("upload", v)
def test_subscriber_modules_never_name_chaining_allows_trigger():
    def names(path):
        tree = ast.parse(pathlib.Path(path).read_text(encoding="utf-8"))
        return {getattr(n, "id", None) or getattr(n, "attr", None) or getattr(n, "name", None)
                for n in ast.walk(tree) if isinstance(n, (ast.Name, ast.Attribute, ast.alias))}
    handlers = BACKEND / "backend/handlers/addon/assetDataCatalog"
    for module in ("dataCatalogFileRouting.py", "dataCatalogLaunches.py", "assetDataCatalogFileSync.py"):
        assert "chaining_allows_trigger" not in names(handlers / module)
    assert "chaining_allows_trigger" in names(BACKEND / "backend/common/workflows/triggerMatching.py")  # control, :207
def test_lg2_predicate_agrees_with_the_provenance_helper():
    md = build_workflow_provenance_metadata("db1", "a1", "SYSTEM_USER", SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID, "e1")
    assert is_catalog_self_write(md)
    assert not is_catalog_self_write(build_workflow_provenance_metadata("db1", "a1", "SYSTEM_USER", "wf-other", "e1"))
def test_revert_stamp_is_not_a_restore_source():                        # a file revert and an asset version revert
    assert "fileRevert" not in VAMS_CHANGE_SOURCE_RESTORE_VALUES
    assert "fileUnarchive" in VAMS_CHANGE_SOURCE_RESTORE_VALUES          # control
def test_relocated_version_launches_nothing(data_catalog_env, prune_stub):
    v = put_object("a1/x.csv", b"x", stamp("fileRelocate"))
    out = invoke_file_sync([s3_event("ObjectCreated:Copy", "a1/x.csv", v)])
    assert out["batchItemFailures"] == [] and sent_messages() == [] and prune_stub.payloads == []
def test_import_records_are_absorbed_by_a_pending_run_and_a_cataloged_version_launches_nothing(data_catalog_env):
    imported = binding(resolved_by="import")
    v = put_object("a1/x.csv", b"x", {})                               # a file that was already in the folder
    record = s3_event("ObjectCreated:Put", "a1/x.csv", v, event_time="2026-11-01T08:00:00.000Z", binding=imported)
    seed_data_catalog_asset(pendingWholeAssetRunId="0a1b2c3d" * 4, pendingWholeAssetReason="capabilityEnabled",
                         pendingSince="2026-11-07T10:00:00Z")          # the enable run, not planned yet
    assert invoke_file_sync([record])["batchItemFailures"] == [] and sent_messages() == []
    seed_data_catalog_asset(); seed_file_record("/x.csv", v)              # that run committed and holds the version
    assert route(record).actions == [Ignore("importAlreadyCataloged")]
    [a] = route(s3_event("ObjectCreated:Put", "a1/x.csv", v)).actions  # control: not an import record
    assert (type(a).__name__, a.version_id) == ("LaunchSingleFile", v)
    w = put_object("a1/x.csv", b"y", {})                               # a version the catalog does not hold
    [a] = route(s3_event("ObjectCreated:Put", "a1/x.csv", w, binding=imported)).actions
    assert (a.version_id, a.reason) == (w, "upload")
def test_lg4_equal_schema_hash_is_a_fixed_point(data_catalog_env):
    body = json.dumps({"schemaVersion": 1, "tables": []}).encode()
    seed_data_catalog_asset(schema_hash=schema_hash(json.loads(body)))
    v = put_object("a1/.vams-catalog/schema.json", body, stamp("workflowExecution", SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID))
    out = invoke_file_sync([s3_event("ObjectCreated:Put", "a1/.vams-catalog/schema.json", v)])
    assert out["batchItemFailures"] == [] and sent_messages() == []
def test_lg5_metadata_and_attribute_records_never_launch(data_catalog_env):
    v = put_object("a1/x.csv", b"x", stamp("fileMetadataUpdate"))
    out = invoke_file_sync([s3_event("ObjectCreated:Put", "a1/x.csv", v)], extra_messages=[
        stream_message("MODIFY", "assetFileMetadata", {"databaseId:assetId": "db1:a1", "filePath": "/x.csv"}),
        stream_message("INSERT", "fileAttribute", {"databaseId:assetId": "db1:a1", "filePath": "/x.csv"})])
    assert out["batchItemFailures"] == [] and sent_messages() == []
def test_lg6_asset_archive_fan_out_requests_no_whole_asset_run(data_catalog_env, prune_stub):
    keys = [f"a1/f{i:02d}.csv" for i in range(50)]
    for k in keys:
        put_object(k, b"x", UPLOAD_STAMP); seed_file_record("/" + k[3:], "v1")
    events = [s3_event("ObjectRemoved:DeleteMarkerCreated", k, archive_object(k)) for k in keys]
    archive_asset_row("db1", "a1")                                     # the row moved first: the gate closes
    assert route(events[0]).actions == [Ignore("assetNotIndexable")]
    invoke_file_sync(events, records_per_message=10)
    assert prune_stub.payloads == [] and sent_messages() == []
    seed_data_catalog_asset()                                             # markers ahead of the asset-row stream
    invoke_file_sync(events, records_per_message=10)
    assert [len(p["relativeFileKeys"]) for p in prune_stub.payloads] == [50] and sent_messages() == []
def test_run_folder_scope_prune_sweep_and_commit_deletions_launch_nothing(data_catalog_env, prune_stub):
    folder = seed_table_record("t", "aaaaaaaaaaaa"); catalog = stamp("workflowExecution",
                                                                     SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID)
    old = "a1/.vams-catalog/tables/t/cccccccccccc/part-x-00000.parquet"; v_old = put_object(old, b"p", catalog)
    delete_object_version(old, v_old)                                  # prune or sweep deletion by VersionId
    assert route(s3_event("ObjectRemoved:Delete", old, v_old)).actions == [Ignore("nonCurrentRunFolderEvent")]
    cur = f"{folder}part-y-00000.parquet"; v_cur = put_object(cur, b"p", catalog)
    assert route(s3_event("ObjectCreated:Copy", cur, v_cur)).actions == [Ignore("catalogSelfWrite")]
    delete_object_version(cur, v_cur)                                  # commit step 3 deletion
    assert route(s3_event("ObjectRemoved:Delete", cur, v_cur)).actions == [MarkCoverageCheckDue()]
    invoke_file_sync([s3_event("ObjectRemoved:Delete", old, v_old), s3_event("ObjectRemoved:Delete", cur, v_cur)])
    assert sent_messages() == [] and prune_stub.payloads == []
def test_stamped_append_copy_its_staging_write_and_staging_delete_launch_nothing(data_catalog_env, prune_stub):
    folder = seed_table_record("t", "aaaaaaaaaaaa"); catalog = stamp("workflowExecution",
                                                                     SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID)
    staged = "a1/.vams-catalog/tables/t/eeeeeeeeeeee/part-z-00000.parquet"   # the run's own, unregistered folder
    v_staged = put_object(staged, b"p", catalog)                       # staging write
    assert route(s3_event("ObjectCreated:Put", staged, v_staged)).actions == [Ignore("catalogSelfWrite")]
    appended = f"{folder}part-z-00000.parquet"
    v_app = h.ENV.s3.copy_object(Bucket="vams-assets", Key=appended, Metadata=catalog, MetadataDirective="REPLACE",
                                 CopySource={"Bucket": "vams-assets", "Key": staged, "VersionId": v_staged})["VersionId"]
    assert route(s3_event("ObjectCreated:Copy", appended, v_app)).actions == [Ignore("catalogSelfWrite")]
    delete_object_version(staged, v_staged)                            # staging delete by VersionId
    assert route(s3_event("ObjectRemoved:Delete", staged, v_staged)).actions == [Ignore("nonCurrentRunFolderEvent")]
    invoke_file_sync([s3_event("ObjectCreated:Put", staged, v_staged), s3_event("ObjectCreated:Copy", appended, v_app),
                      s3_event("ObjectRemoved:Delete", staged, v_staged)])
    assert sent_messages() == [] and prune_stub.payloads == []
def test_foreign_overwrite_of_a_current_part_launches_a_catalog_edit_repair(data_catalog_env):
    folder = seed_table_record("t", "aaaaaaaaaaaa"); seed_file_record("/x.csv", "v1", ("t",))
    part = f"{folder}part-{source_key('/x.csv')}-00000.parquet"
    invoke_file_sync([s3_event("ObjectCreated:Put", part, put_object(part, b"p", UPLOAD_STAMP))])
    assert [(m["relativeFileKey"], m["versionId"], m["reason"]) for m in sent_messages()] == [
        ("/x.csv", "v1", "catalogEdit")]