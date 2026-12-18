# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The file subscriber's routing (spec 6.2 and the M1 to M20 matrix of the gap analysis): provenance from the
pinned version, the bind, the gate, removals, the catalog's own folder and the handler's batch behaviour."""

import hashlib
import io
import json
import os
from types import SimpleNamespace

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.response import StreamingBody
from botocore.stub import Stubber, UnStubbedResponseError
from unittest.mock import MagicMock

from backend.backend.common.addonConstants import SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID
from backend.backend.common.fileAttribution import FileAttribution, RegistrationUnavailableError
from backend.backend.common.s3MetadataKeys import VAMS_CHANGE_SOURCE_RELOCATION_VALUES
from backend.backend.handlers.addon.assetDataCatalog import assetDataCatalogFileSync, dataCatalogFileRouting
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogFileRouting import (
    DropFileRows, Ignore, KeyTruth, MarkCoverageCheckDue, PruneInvokeError, RemoveFile,
    RequestWholeAsset, RestoreFileIndex, classify_key_truth, invoke_prune)
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogKeys import (
    file_record_prefix, schema_hash, single_file_run_id, source_key)
from backend.tests.handlers.addon.assetDataCatalog import dataCatalogSubscriberHarness as h
from backend.tests.handlers.addon.assetDataCatalog.dataCatalogSubscriberHarness import (
    UPLOAD_STAMP, archive_asset_row, archive_object, asset_record, binding, delete_asset_rows, delete_object_version,
    invoke_file_sync, put_object, restore_object, route, s3_event, seed_data_catalog_asset, seed_file_record,
    seed_registration, seed_table_record, sent_messages, set_index_ready, stamp, stream_message)

pytestmark = pytest.mark.unit

KEY, REL = "a1/data/x.csv", "/data/x.csv"
SOURCE_ROWS = [  # (id, vams-changesource, vams-changeworkflowid, expected)
    ("M1-upload", "upload", "", ("launch", "upload")),
    ("M2-other-workflow", "workflowExecution", "wf-other", ("launch", "upload")),
    ("M2-no-workflow-id", "workflowExecution", "", ("launch", "upload")),
    ("M2-catalog-workflow", "workflowExecution", "system-asset-data-catalog", ("ignore", "catalogSelfWrite")),
    ("M3-direct", "direct", "", ("launch", "upload")),
    ("M4-prestamped-copy", "fileCopy", "", ("launch", "upload")),
    ("M4-prestamped-catalog-stamp", "workflowExecution", "system-asset-data-catalog",
     ("ignore", "catalogSelfWrite")),                                  # spoofable: a writer can claim the stamp
    ("M5-copy", "fileCopy", "", ("launch", "upload")),
    ("M6-move", "fileMove", "", ("launch", "upload")),
    ("M6-rename", "fileRename", "", ("launch", "upload")),
    ("M8-file-unarchive", "fileUnarchive", "", ("launch", "upload")),
    ("M9-M14-file-revert", "fileRevert", "", ("launch", "upload")),   # a file revert, an asset version revert
    ("M12-asset-unarchive-stamp", "assetUnarchive", "", ("launch", "upload")),
    ("M15-set-primary-type", "fileMetadataUpdate", "", ("ignore", "metadataOnly")),
    ("file-relocate", "fileRelocate", "", ("ignore", "relocatedVersion")),   # the same bytes at a new key
    ("missing-change-source", None, "", ("launch", "upload")),
]

def test_relocation_sources_are_the_one_core_names():
    assert VAMS_CHANGE_SOURCE_RELOCATION_VALUES == {"fileRelocate"}    # the set route_s3 ignores

@pytest.mark.parametrize("case_id,source,workflow_id,expected", SOURCE_ROWS, ids=[r[0] for r in SOURCE_ROWS])
def test_live_source_file_routes_by_pinned_provenance(data_catalog_env, case_id, source, workflow_id, expected):
    v = put_object(KEY, b"a", stamp(source, workflow_id))
    d = route(s3_event("ObjectCreated:Put", KEY, v))
    assert (d.database_id, d.asset_id, d.generation) == ("db1", "a1", 4)
    if expected[0] == "ignore":
        assert d.actions == [Ignore(expected[1])]
    else:
        [a] = d.actions
        assert (a.relative_file_key, a.version_id, a.reason) == (REL, v, expected[1])
        assert (a.change_source, a.change_workflow_id) == (source or "direct", workflow_id)

def test_unstamped_pinned_version_binds_by_location_and_launches_the_current_version(data_catalog_env):  # M3
    v1 = put_object(KEY, b"a", {})                                     # no stamp at all: the location index binds
    v2 = put_object(KEY, b"b", stamp("fileCopy"))
    [a] = route(s3_event("ObjectCreated:Put", KEY, v1)).actions
    assert (a.relative_file_key, a.version_id, a.reason, a.change_source) == (REL, v2, "upload", "direct")

def test_provenance_is_read_from_the_pinned_version(data_catalog_env):          # §6.2 steps 3 and 5
    catalog = {"vams-changesource": "workflowExecution",
               "vams-changeworkflowid": SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID}
    v1 = put_object(KEY, b"a", catalog); put_object(KEY, b"a", stamp("fileCopy"))      # the newer version is not read
    assert route(s3_event("ObjectCreated:Put", KEY, v1)).actions == [Ignore("catalogSelfWrite")]
    v3 = put_object("a1/y.csv", b"a", {"vams-changesource": "upload"})                 # control
    v4 = put_object("a1/y.csv", b"a", stamp("fileCopy"))
    [a] = route(s3_event("ObjectCreated:Put", "a1/y.csv", v3)).actions
    assert (a.relative_file_key, a.version_id, a.change_source) == ("/y.csv", v4, "upload")

def test_pinned_version_that_is_gone_is_superseded(data_catalog_env):
    v1 = put_object(KEY, b"a", UPLOAD_STAMP); put_object(KEY, b"b", UPLOAD_STAMP)
    delete_object_version(KEY, v1)                                     # the key is LIVE; the event's version is gone
    assert route(s3_event("ObjectCreated:Put", KEY, v1)).actions == [Ignore("supersededEvent")]

def test_attribute_object_gets_the_binding_the_stamp_reader_and_the_stamped_registration(data_catalog_env, mocker):
    spy = mocker.spy(dataCatalogFileRouting, "attribute_object")
    v = put_object(KEY, b"a", UPLOAD_STAMP)
    route(s3_event("ObjectCreated:Put", KEY, v, binding=binding(), bucket_id="b1"))
    [call] = spy.call_args_list                                        # one call: no second try on another version
    assert call.args == ("vams-assets", KEY)
    kw = call.kwargs
    assert (kw["binding"], kw["include_archived"], kw["registration_bucket_id"]) == (binding(), False, "b1")
    assert kw["asset_table"] is h.ENV.asset_table and kw["buckets_table"] is h.ENV.bucket_table
    assert kw["asset_table_name"] == h.ENV.asset_table.name and kw["read_stamp"]() == UPLOAD_STAMP

def test_binding_names_the_asset_and_a_binding_of_another_registration_is_not_used(data_catalog_env):
    seed_data_catalog_asset(asset="u1", root_key="a1/data/", indexed=False)   # inside a1's folder, not in the index
    v = put_object(KEY, b"a", UPLOAD_STAMP)
    d = route(s3_event("ObjectCreated:Put", KEY, v, binding=binding(asset_id="u1")))
    assert (d.asset_id, d.actions[0].relative_file_key) == ("u1", "/x.csv")
    d = route(s3_event("ObjectCreated:Put", KEY, v, binding=binding(asset_id="u1", bucket_id="b2")))
    assert (d.asset_id, d.actions[0].relative_file_key) == ("a1", REL)      # refused: the index answers

@pytest.mark.parametrize("ready,metadata,expected", [
    (True, stamp("upload", asset_id="n1"), "unboundKey"),             # a miss once the index is ready is final
    (False, stamp("upload", asset_id="n1"), "n1"),                    # before readiness: the stamp
    (False, {}, "n1"),                                                # before readiness: the first folder
    (False, stamp("upload", asset_id="a1"), "n1")])                   # a stamp whose asset does not hold the key
def test_unindexed_asset_binds_only_before_the_index_is_ready(data_catalog_env, ready, metadata, expected):
    seed_data_catalog_asset(asset="n1", indexed=False); set_index_ready(ready)
    v = put_object("n1/x.csv", b"a", metadata)
    d = route(s3_event("ObjectCreated:Put", "n1/x.csv", v))
    if expected == "unboundKey":
        assert d.actions == [Ignore("unboundKey")]
    else:
        assert (d.asset_id, d.actions[0].relative_file_key, d.actions[0].version_id) == (expected, "/x.csv", v)

def test_owner_in_another_registration_than_the_stamped_one_is_unbound(data_catalog_env):
    seed_registration("b3", base_prefix="team/")                       # a second registration of vams-assets
    v = put_object(KEY, b"a", UPLOAD_STAMP)
    assert route(s3_event("ObjectCreated:Put", KEY, v, bucket_id="b3")).actions == [Ignore("unboundKey")]
    seed_registration("b4", duplicateOfBucketId="b1")                  # a row that duplicates b1 stands for b1
    for stamped in ("b4", "b1", None):                                 # None: a record with no stamp checks nothing
        [a] = route(s3_event("ObjectCreated:Put", KEY, v, bucket_id=stamped)).actions
        assert a.relative_file_key == REL

@pytest.mark.parametrize("attributes", [{"retired": True}, {"source": "runtime", "status": "disabled"}])
def test_registration_that_is_not_active_is_skipped_before_any_s3_call(data_catalog_env, attributes):
    seed_registration("b1", **attributes)
    s3 = boto3.client("s3"); Stubber(s3).activate()                    # any S3 call raises
    for stamped in ("b1", None):
        record = s3_event("ObjectCreated:Put", KEY, "v1", bucket_id=stamped)
        assert route(record, s3_client=s3).actions == [Ignore("bucketNotConnected")]

def test_owner_on_a_registration_that_is_not_active_is_skipped(data_catalog_env):
    seed_registration("b3", source="runtime", status="disabled")       # same bucket and prefix as the active b1
    seed_data_catalog_asset(asset="r1", bucket_id="b3")
    v = put_object("r1/x.csv", b"a", UPLOAD_STAMP)
    assert route(s3_event("ObjectCreated:Put", "r1/x.csv", v)).actions == [Ignore("bucketNotConnected")]

def test_key_in_a_bucket_with_no_registration_is_unbound(data_catalog_env):
    h.ENV.bucket_table.delete_item(Key={"bucketId": "b2", "bucketName:baseAssetsPrefix": "vams-other:/"})
    v = put_object("a1/x.csv", b"a", UPLOAD_STAMP, bucket="vams-other")
    assert route(s3_event("ObjectCreated:Put", "a1/x.csv", v, bucket="vams-other")).actions == [
        Ignore("unboundKey")]

def test_location_two_live_assets_claim_is_ambiguous(data_catalog_env):
    seed_data_catalog_asset(db="db2", asset="a1")                         # db1/a1 and db2/a1 both stored at a1/
    v = put_object(KEY, b"a", UPLOAD_STAMP)
    assert route(s3_event("ObjectCreated:Put", KEY, v)).actions == [Ignore("ambiguousLocation")]

def test_empty_segment_path_is_ignored_beside_its_sibling(data_catalog_env, prune_stub):
    v = put_object("a1//x.csv", b"a", UPLOAD_STAMP); w = put_object("a1/x.csv", b"b", UPLOAD_STAMP)
    assert route(s3_event("ObjectCreated:Put", "a1//x.csv", v)).actions == [Ignore("emptySegment")]
    [a] = route(s3_event("ObjectCreated:Put", "a1/x.csv", w)).actions  # "//x.csv" is never folded onto "/x.csv"
    assert (a.relative_file_key, a.version_id) == ("/x.csv", w)
    before = asset_record(); marker = archive_object("a1//x.csv")
    out = invoke_file_sync([s3_event("ObjectCreated:Put", "a1//x.csv", v),
                            s3_event("ObjectRemoved:DeleteMarkerCreated", "a1//x.csv", marker)])
    assert out["batchItemFailures"] == [] and sent_messages() == [] and prune_stub.payloads == []
    assert asset_record() == before                                    # no launch, no removal, no state write

@pytest.mark.parametrize("error", [RegistrationUnavailableError("b1"),
                                   ClientError({"Error": {"Code": "ThrottlingException"}}, "Query")])
def test_unreadable_attribution_fails_the_record(data_catalog_env, mocker, error):
    mocker.patch.object(dataCatalogFileRouting, "attribute_object", side_effect=error)
    v = put_object(KEY, b"a", UPLOAD_STAMP)
    out = invoke_file_sync([s3_event("ObjectCreated:Put", KEY, v)])
    assert out["batchItemFailures"] == [{"itemIdentifier": "m0"}] and sent_messages() == []

def test_init_marker_is_skipped_only_in_a_derived_root(data_catalog_env):
    v = put_object("a1/run/init", b"", UPLOAD_STAMP)                   # a1/ is b1's derived location for a1
    assert route(s3_event("ObjectCreated:Put", "a1/run/init", v)).actions == [Ignore("pathSkip")]
    seed_registration("b5", base_prefix="team1/", assetLayout="{databaseId}/{assetId}")
    seed_data_catalog_asset(db="dbA", asset="a9", bucket_id="b5", root_key="team1/dbA/a9/")
    v = put_object("team1/dbA/a9/init", b"", UPLOAD_STAMP)             # derived under the second layout
    assert route(s3_event("ObjectCreated:Put", "team1/dbA/a9/init", v)).actions == [Ignore("pathSkip")]
    seed_data_catalog_asset(asset="c1", root_key="data/c1/")              # a stored root that is not derived
    v = put_object("data/c1/run/init", b"x", UPLOAD_STAMP)
    [a] = route(s3_event("ObjectCreated:Put", "data/c1/run/init", v)).actions
    assert (a.relative_file_key, a.version_id, a.reason) == ("/run/init", v, "upload")

def _entry(key, version_id, latest=False):
    return {"Key": key, "VersionId": version_id, "IsLatest": latest}

def test_key_under_more_delete_markers_than_one_page_is_archived():
    s3 = MagicMock()
    s3.list_object_versions.side_effect = [
        {"DeleteMarkers": [_entry(KEY, "m3", True), _entry(KEY, "m2")], "IsTruncated": True,
         "NextKeyMarker": KEY, "NextVersionIdMarker": "m2"},
        {"DeleteMarkers": [_entry(KEY, "m1")], "Versions": [_entry(KEY, "v1")], "IsTruncated": False}]
    assert classify_key_truth(s3, "vams-assets", KEY) == KeyTruth("ARCHIVED", None)
    assert s3.list_object_versions.call_count == 2                     # a first page of markers is not GONE
    assert s3.list_object_versions.call_args.kwargs["VersionIdMarker"] == "m2"

def test_key_with_delete_markers_only_is_gone_and_a_longer_key_is_not_read():
    s3 = MagicMock()
    s3.list_object_versions.return_value = {
        "DeleteMarkers": [_entry(KEY, "m1", True)], "Versions": [_entry(KEY + ".bak", "v9", True)],
        "IsTruncated": False}
    assert classify_key_truth(s3, "vams-assets", KEY) == KeyTruth("GONE", None)
    s3.list_object_versions.return_value = {"Versions": [_entry(KEY, "v2", True), _entry(KEY, "v1")]}
    assert classify_key_truth(s3, "vams-assets", KEY) == KeyTruth("LIVE", "v2")   # control

def test_removal_event_on_live_key_is_a_restore_pinned_to_the_listed_version(data_catalog_env):  # F6, M12
    v1 = put_object(KEY, b"a", UPLOAD_STAMP)
    marker = archive_object(KEY)
    restore_object(KEY, marker)
    [a] = route(s3_event("ObjectRemoved:Delete", KEY, marker)).actions
    assert (a.relative_file_key, a.version_id, a.reason) == (REL, v1, "upload")

def test_f6_restore_of_a_file_metadata_update_version_launches_upload(data_catalog_env):  # F6 "whatever change source"
    v1 = put_object(KEY, b"a", stamp("fileMetadataUpdate"))
    assert route(s3_event("ObjectCreated:Put", KEY, v1)).actions == [Ignore("metadataOnly")]   # control
    marker = archive_object(KEY)
    restore_object(KEY, marker)
    [a] = route(s3_event("ObjectRemoved:Delete", KEY, marker)).actions
    assert (a.version_id, a.reason) == (v1, "upload")

def test_created_event_on_archived_or_gone_key_is_superseded(data_catalog_env):
    v1 = put_object(KEY, b"a", UPLOAD_STAMP); archive_object(KEY)
    assert route(s3_event("ObjectCreated:Put", KEY, v1)).actions == [Ignore("supersededEvent")]  # ARCHIVED
    v2 = put_object("a1/y.csv", b"a", UPLOAD_STAMP); delete_object_version("a1/y.csv", v2)
    assert route(s3_event("ObjectCreated:Put", "a1/y.csv", v2)).actions == [Ignore("supersededEvent")]  # GONE

def test_archived_source_marks_rows_and_removes(data_catalog_env):          # M6 source, M7
    v1 = put_object(KEY, b"a", UPLOAD_STAMP); marker = archive_object(KEY)
    assert route(s3_event("ObjectRemoved:DeleteMarkerCreated", KEY, marker)).actions == [RemoveFile(REL, True)]

def test_gone_source_deletes_rows_and_removes(data_catalog_env):            # M10
    v1 = put_object(KEY, b"a", UPLOAD_STAMP); delete_object_version(KEY, v1)
    assert route(s3_event("ObjectRemoved:Delete", KEY, v1)).actions == [RemoveFile(REL, False)]

def test_asset_archive_closes_the_gate_and_asset_delete_is_unbound(data_catalog_env):  # M11, M13
    v1 = put_object(KEY, b"a", UPLOAD_STAMP); marker = archive_object(KEY)
    archive_asset_row("db1", "a1")                                     # M11: the `#deleted` row binds
    assert route(s3_event("ObjectRemoved:DeleteMarkerCreated", KEY, marker)).actions == [Ignore("assetNotIndexable")]
    delete_asset_rows("db1", "a1")                                     # M13: both rows removed
    assert route(s3_event("ObjectRemoved:DeleteMarkerCreated", KEY, marker)).actions == [Ignore("unboundKey")]

@pytest.mark.parametrize("capabilities,state", [((), "enabled"), (("dataCatalogued",), "deregistered"),
                                                (("dataCatalogued",), "deregistering"),
                                                (("dataCatalogued",), None)])
def test_capability_absent_or_state_not_enabled_closes_the_gate(data_catalog_env, capabilities, state):
    seed_data_catalog_asset(capabilities=capabilities, state=state)
    v = put_object(KEY, b"a", UPLOAD_STAMP)
    assert route(s3_event("ObjectCreated:Put", KEY, v)).actions == [Ignore("assetNotIndexable")]
def test_enabling_state_passes_the_gate(data_catalog_env):                 # control for the gate cases
    seed_data_catalog_asset(state="enabling")
    v = put_object(KEY, b"a", UPLOAD_STAMP)
    assert [type(a).__name__ for a in route(s3_event("ObjectCreated:Put", KEY, v)).actions] == ["LaunchSingleFile"]

@pytest.mark.parametrize("pinned", [{}, {"assetid": "zz", "databaseid": "db1"},       # no ids; unknown asset
                                    {"assetid": "a2", "databaseid": "db1"},           # a2 lives in bucket b2
                                    {"assetid": "a3", "databaseid": "db1"}])          # a3's root "a3/" lacks the key
def test_stamp_ids_of_the_pinned_version_never_move_a_key_out_of_its_location(data_catalog_env, pinned):
    seed_data_catalog_asset(asset="a2", bucket_id="b2", bucket_name="vams-other"); seed_data_catalog_asset(asset="a3")
    v1 = put_object(KEY, b"a", pinned)
    for ready in (True, False):                                        # the index answers in both states
        set_index_ready(ready)
        d = route(s3_event("ObjectCreated:Put", KEY, v1))
        assert (d.database_id, d.asset_id, d.actions[0].version_id) == ("db1", "a1", v1)

def test_archived_and_gone_keys_attribute_with_include_archived_and_no_stamp_reader(data_catalog_env, mocker):
    put_object(KEY, b"a", UPLOAD_STAMP); marker = archive_object(KEY)
    spy = mocker.spy(dataCatalogFileRouting, "attribute_object")
    route(s3_event("ObjectRemoved:DeleteMarkerCreated", KEY, marker))
    assert spy.call_count == 1
    assert (spy.call_args.kwargs["include_archived"], spy.call_args.kwargs["read_stamp"]) == (True, None)
    mocker.patch.object(dataCatalogFileRouting, "attribute_object", return_value=FileAttribution("notAttributed"))
    assert route(s3_event("ObjectRemoved:DeleteMarkerCreated", KEY, marker)).actions == [Ignore("unboundKey")]

def test_cross_region_bucket_dropped_before_any_s3_call(data_catalog_env, mocker):
    s3 = boto3.client("s3"); stubber = Stubber(s3); stubber.activate()       # no queued responses
    record = s3_event("ObjectCreated:Put", KEY, "v1")
    mocker.patch.object(dataCatalogFileRouting, "bucket_region_for_name", return_value="eu-west-1")
    assert route(record, s3_client=s3).actions == [Ignore("crossRegionBucket")]
    dataCatalogFileRouting.bucket_region_for_name.return_value = "us-east-1"  # control: the stub raises on a call
    with pytest.raises(UnStubbedResponseError):
        route(record, s3_client=s3)

def test_failed_classification_read_fails_the_record_and_sends_nothing(data_catalog_env, mocker):
    # The Region lookup itself (a failed buckets-table read falls back to the deployment Region and is retried) is
    # core's, held by its own tests: this suite runs against the s3 test double, which has no such read.
    truth = mocker.patch.object(dataCatalogFileRouting, "classify_key_truth", side_effect=ClientError(
        {"Error": {"Code": "PermanentRedirect"}}, "ListObjectVersions"))
    out = invoke_file_sync([s3_event("ObjectCreated:Put", KEY, "v1")])
    assert truth.call_count == 1                                       # the record went on past step 1
    assert out["batchItemFailures"] == [{"itemIdentifier": "m0"}] and sent_messages() == []


def test_schema_json_hash_equal_unchanged_differs_launches_schema_change(data_catalog_env):
    body = json.dumps({"schemaVersion": 1, "tables": []}).encode()
    v = put_object("a1/catalog/schema.json", body, UPLOAD_STAMP)
    seed_data_catalog_asset(schema_hash=schema_hash(json.loads(body)))
    assert route(s3_event("ObjectCreated:Put", "a1/catalog/schema.json", v)).actions == [Ignore("schemaUnchanged")]
    seed_data_catalog_asset(schema_hash="h0")
    assert route(s3_event("ObjectCreated:Put", "a1/catalog/schema.json", v)).actions == [
        RequestWholeAsset("schemaChange")]
    bad = put_object("a1/catalog/schema.json", b"{not json", UPLOAD_STAMP)
    assert route(s3_event("ObjectCreated:Put", "a1/catalog/schema.json", bad)).actions == [
        RequestWholeAsset("schemaChange")]

def test_schema_json_archived_keeps_last_schema(data_catalog_env):
    put_object("a1/catalog/schema.json", b"{}", UPLOAD_STAMP); marker = archive_object("a1/catalog/schema.json")
    before = asset_record()
    d = route(s3_event("ObjectRemoved:DeleteMarkerCreated", "a1/catalog/schema.json", marker))
    assert d.actions == [Ignore("schemaMissing")] and asset_record() == before

def test_catalog_stamped_schema_json_is_not_skipped(data_catalog_env):
    v = put_object("a1/catalog/schema.json", json.dumps({"schemaVersion": 1, "tables": []}).encode(),
                   stamp("workflowExecution", SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID))
    assert route(s3_event("ObjectCreated:Put", "a1/catalog/schema.json", v)).actions == [
        RequestWholeAsset("schemaChange")]                             # seeded hash "h1" differs

def test_current_run_folder_foreign_or_archived_part_launches_catalog_edit_per_source(data_catalog_env):
    folder = seed_table_record("t", "aaaaaaaaaaaa")
    seed_file_record(REL, "v1", ("t",)); seed_file_record(REL, "v0", ("t",), state="archived")
    part = f"{folder}part-{source_key(REL)}-00000.parquet"
    expected = ["LaunchSingleFile", REL, "v1", "catalogEdit"]
    v = put_object(part, b"p", UPLOAD_STAMP)                           # LIVE, foreign provenance
    [a] = route(s3_event("ObjectCreated:Put", part, v)).actions
    assert [type(a).__name__, a.relative_file_key, a.version_id, a.reason] == expected
    marker = archive_object(part)                                      # ARCHIVED
    [a] = route(s3_event("ObjectRemoved:DeleteMarkerCreated", part, marker)).actions
    assert [type(a).__name__, a.relative_file_key, a.version_id, a.reason] == expected

def test_current_file_index_part_foreign_requests_restore(data_catalog_env):
    folder = seed_table_record("file_index", "bbbbbbbbbbbb")
    v = put_object(f"{folder}part-all-00000.parquet", b"p", UPLOAD_STAMP)
    assert route(s3_event("ObjectCreated:Put", f"{folder}part-all-00000.parquet", v)).actions == [RestoreFileIndex()]

def test_current_run_folder_gone_part_marks_coverage_check_due(data_catalog_env):
    folder = seed_table_record("t", "aaaaaaaaaaaa"); part = f"{folder}part-{source_key(REL)}-00000.parquet"
    v = put_object(part, b"p", stamp("workflowExecution", SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID))
    delete_object_version(part, v)
    assert route(s3_event("ObjectRemoved:Delete", part, v)).actions == [MarkCoverageCheckDue()]
    invoke_file_sync([s3_event("ObjectRemoved:Delete", part, v)])
    assert asset_record()["coverageCheckDue"] is True

def test_non_current_run_folder_any_class_launches_nothing(data_catalog_env):
    seed_table_record("t", "aaaaaaaaaaaa"); old = "a1/catalog/tables/t/cccccccccccc/part-x-00000.parquet"
    v = put_object(old, b"p", UPLOAD_STAMP)
    assert route(s3_event("ObjectCreated:Put", old, v)).actions == [Ignore("nonCurrentRunFolderEvent")]     # LIVE
    marker = archive_object(old)
    assert route(s3_event("ObjectRemoved:DeleteMarkerCreated", old, marker)).actions == [
        Ignore("nonCurrentRunFolderEvent")]                                                                   # ARCHIVED
    restore_object(old, marker); delete_object_version(old, v)
    assert route(s3_event("ObjectRemoved:Delete", old, v)).actions == [Ignore("nonCurrentRunFolderEvent")]  # GONE

def test_byo_live_launches_catalog_edit_and_byo_removed_drops_rows(data_catalog_env, prune_stub):
    seed_table_record("byo", None, source="catalog"); key = "a1/catalog/tables/byo/f.parquet"
    v = put_object(key, b"p", UPLOAD_STAMP); seed_file_record("/catalog/tables/byo/f.parquet", v, ("byo",))
    [a] = route(s3_event("ObjectCreated:Put", key, v)).actions
    assert (a.relative_file_key, a.version_id, a.reason) == ("/catalog/tables/byo/f.parquet", v, "catalogEdit")
    marker = archive_object(key)
    assert route(s3_event("ObjectRemoved:DeleteMarkerCreated", key, marker)).actions == [
        DropFileRows("/catalog/tables/byo/f.parquet")]
    invoke_file_sync([s3_event("ObjectRemoved:DeleteMarkerCreated", key, marker)])
    assert query_file_rows("/catalog/tables/byo/f.parquet") == [] and prune_stub.payloads == []

def test_other_catalog_path_is_ignored(data_catalog_env):
    for key in ("a1/catalog/notes.txt", "a1/catalog/tables/unknown/x.parquet"):   # the second has no TABLE# row
        v = put_object(key, b"n", UPLOAD_STAMP)
        assert route(s3_event("ObjectCreated:Put", key, v)).actions == [Ignore("otherCatalogPathEvent")]

def test_an_upload_sends_the_v1_message_of_the_assets_recorded_waiting_run(data_catalog_env):
    v = put_object(KEY, b"a", UPLOAD_STAMP)
    invoke_file_sync([s3_event("ObjectCreated:Put", KEY, v)])
    run_id = asset_record()["pendingWholeAssetRunId"]
    assert sent_messages() == [{"schemaVersion": 1, "databaseId": "db1", "assetId": "a1", "relativeFileKey": "/",
                                "versionId": "", "runId": run_id, "chunk": 0, "deferCount": 0, "slotWaits": 0,
                                "reason": "coalesced"}]               # no triggerType: the launcher marks every run
    # The single-file run id rule stays for the repairs that still launch one file.
    assert hashlib.sha1(f"db1|a1|{REL}|{v}".encode()).hexdigest()[:32] == single_file_run_id("db1", "a1", REL, v)

# handler level
def test_stream_units_on_the_file_topic_launch_nothing(data_catalog_env, prune_stub):  # M16, M17, M18, M20
    out = invoke_file_sync([], extra_messages=[
        stream_message("MODIFY", "assetFileMetadata", {"databaseId:assetId": "db1:a1", "filePath": REL}),  # M16
        stream_message("INSERT", "fileAttribute", {"databaseId:assetId": "db1:a1", "filePath": REL}),      # M17
        stream_message("MODIFY", "assetFileMetadata", {"databaseId:assetId": "db1:a1", "filePath": "/"}),  # M18
        stream_message("INSERT", "assetFileMetadata", {"databaseId:assetId": "db1:a1",
                                                       "filePath": "REINDEX_METADATA_RECORD"})])           # M20
    assert out["batchItemFailures"] == [] and sent_messages() == [] and prune_stub.payloads == []

def test_removals_grouped_into_one_prune_invoke_per_asset(data_catalog_env, prune_stub):
    events = []
    for k in ("a1/b.csv", "a1/a.csv"):
        put_object(k, b"a", UPLOAD_STAMP); events.append(s3_event("ObjectRemoved:DeleteMarkerCreated", k,
                                                                  archive_object(k)))
    out = invoke_file_sync(events)                                     # two messages, m0 and m1
    assert prune_stub.payloads == [{"operation": "removeFiles", "databaseId": "db1", "assetId": "a1",
                                    "relativeFileKeys": ["/a.csv", "/b.csv"], "tableNames": [],
                                    "generationSeen": 4}]
    assert prune_stub.function_names == ["assetDataCatalogPrune"] and out["batchItemFailures"] == []

def test_prune_function_error_fails_every_contributing_record(data_catalog_env, prune_stub):
    events = []
    for k in ("a1/a.csv", "a1/b.csv"):
        put_object(k, b"a", UPLOAD_STAMP); events.append(s3_event("ObjectRemoved:DeleteMarkerCreated", k,
                                                                  archive_object(k)))
    events.append(s3_event("ObjectCreated:Put", "a1/c.csv", put_object("a1/c.csv", b"c", UPLOAD_STAMP)))
    prune_stub.raise_next(PruneInvokeError("assetDataCatalogPrune removeFiles: Unhandled"))
    out = invoke_file_sync(events)
    assert out["batchItemFailures"] == [{"itemIdentifier": "m0"}, {"itemIdentifier": "m1"}]
    assert [(m["relativeFileKey"], m["reason"]) for m in sent_messages()] == [("/", "coalesced")]

def test_invoke_prune_raises_on_function_error_and_returns_the_payload_otherwise():
    client = boto3.client("lambda", region_name="us-east-1"); stubber = Stubber(client)
    payload = {"operation": "removeFiles", "databaseId": "db1", "assetId": "a1", "relativeFileKeys": ["/a.csv"],
               "tableNames": [], "generationSeen": 4}
    params = {"FunctionName": "assetDataCatalogPrune", "InvocationType": "RequestResponse",
              "Payload": json.dumps(payload).encode("utf-8")}
    stubber.add_response("invoke", {"StatusCode": 200, "FunctionError": "Unhandled",
                                    "Payload": StreamingBody(io.BytesIO(b'{"errorMessage": "x"}'), 21)}, params)
    body = b'{"operation": "removeFiles", "outcome": "committed", "runKey": "abc"}'
    stubber.add_response("invoke", {"StatusCode": 200, "Payload": StreamingBody(io.BytesIO(body), len(body))}, params)
    with stubber:
        with pytest.raises(PruneInvokeError):
            invoke_prune(client, "assetDataCatalogPrune", payload)
        assert invoke_prune(client, "assetDataCatalogPrune", payload) == json.loads(body)

def test_identical_run_ids_in_one_invocation_are_sent_once(data_catalog_env):
    v = put_object(KEY, b"a", UPLOAD_STAMP)
    out = invoke_file_sync([s3_event("ObjectCreated:Put", KEY, v)] * 2)
    assert len(sent_messages()) == 1 and out["batchItemFailures"] == []

def test_whole_asset_request_goes_through_send_whole_asset_run(data_catalog_env, mocker):
    spy = mocker.patch.object(assetDataCatalogFileSync.dataCatalogState, "send_whole_asset_run",
                              return_value="sent")
    v = put_object("a1/catalog/schema.json", b"{not json", UPLOAD_STAMP)
    invoke_file_sync([s3_event("ObjectCreated:Put", "a1/catalog/schema.json", v)])
    assert spy.call_count == 1
    assert spy.call_args.args[2:] == (os.environ["ASSET_DATA_CATALOG_LAUNCHER_QUEUE_URL"], "db1", "a1",
                                      "schemaChange", "2026-11-07T10:00:00Z")

def test_invocation_logs_one_metrics_line_with_counts_by_name(data_catalog_env, mocker):
    log = mocker.patch.object(assetDataCatalogFileSync, "logger", MagicMock())   # safeLogger is a no-op in tests
    v = put_object("a1/catalog/notes.txt", b"n", UPLOAD_STAMP)
    invoke_file_sync([s3_event("ObjectCreated:Put", "a1/x.previewFile.png", "v0"),
                      s3_event("ObjectCreated:Put", "a1/catalog/notes.txt", v)])
    lines = [c.args[0] for c in log.info.call_args_list if "dataCatalogMetrics" in str(c.args[0])]
    assert [json.loads(line) for line in lines] == [{"dataCatalogMetrics": {"otherCatalogPathEvent": 1, "pathSkip": 1}}]

def test_decode_failure_fails_only_its_record(data_catalog_env):
    v = put_object(KEY, b"a", UPLOAD_STAMP)
    out = invoke_file_sync([s3_event("ObjectCreated:Put", KEY, v)], extra_messages=["not json"])
    assert out["batchItemFailures"] == [{"itemIdentifier": "m1"}] and len(sent_messages()) == 1

def test_applied_writes_are_audited_as_asset_data_catalog_file_sync(data_catalog_env, prune_stub, mocker):  # L-10
    audit = mocker.patch.object(assetDataCatalogFileSync, "log_action")
    mocker.patch.object(assetDataCatalogFileSync, "current_audit_context", return_value=SimpleNamespace(event={}))
    v = put_object(KEY, b"a", UPLOAD_STAMP)
    put_object("a1/b.csv", b"b", UPLOAD_STAMP); marker = archive_object("a1/b.csv")
    invoke_file_sync([s3_event("ObjectCreated:Put", KEY, v),
                      s3_event("ObjectRemoved:DeleteMarkerCreated", "a1/b.csv", marker),
                      s3_event("ObjectCreated:Put", "a1/x.previewFile.png", "v0")])   # an Ignore records nothing
    calls = audit.call_args_list
    assert {c.args[1] for c in calls} == {"assetDataCatalogFileSync"}
    assert sorted((c.kwargs["details"]["operation"], c.kwargs["file_path"] or "", c.kwargs["outcome"])
                  for c in calls) == [("removeFile", "/b.csv", "success"), ("removeFiles", "", "success"),
                                      ("wholeAssetRun", "", "success")]
    assert {(c.kwargs["database_id"], c.kwargs["asset_id"]) for c in calls} == {("db1", "a1")}
    audit.reset_mock()
    put_object("a1/c.csv", b"c", UPLOAD_STAMP); marker = archive_object("a1/c.csv")
    prune_stub.raise_next(PruneInvokeError("assetDataCatalogPrune removeFiles: Unhandled"))
    invoke_file_sync([s3_event("ObjectRemoved:DeleteMarkerCreated", "a1/c.csv", marker)])
    assert [(c.kwargs["outcome"], c.kwargs["reason"]) for c in audit.call_args_list
            if c.kwargs["details"]["operation"] == "removeFiles"] == [("failed", "internal")]

def test_entry_log_is_the_event_summary(data_catalog_env, mocker):                 # backend Rule 9
    summary = mocker.patch.object(assetDataCatalogFileSync, "event_log_summary", return_value="summary-line")
    log = mocker.patch.object(assetDataCatalogFileSync, "logger", MagicMock())
    invoke_file_sync([s3_event("ObjectCreated:Put", KEY, put_object(KEY, b"a", UPLOAD_STAMP))])
    assert summary.call_count == 1 and summary.call_args.args[0]["Records"][0]["messageId"] == "m0"
    assert "summary-line" in str(log.info.call_args_list[0].args[0])

def query_file_rows(relative_file_key):
    from boto3.dynamodb.conditions import Key
    return h.ENV.state_table.query(KeyConditionExpression=Key("databaseId:assetId").eq("db1:a1")
                                   & Key("recordKey").begins_with(file_record_prefix(relative_file_key)),
                                   ConsistentRead=True)["Items"]
