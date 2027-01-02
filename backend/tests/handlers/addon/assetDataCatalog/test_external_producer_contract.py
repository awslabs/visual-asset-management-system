# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The rules of the external producer contract that the subscriber enforces, one test per rule. The page
`docs/developer/addon/asset-data-catalog/external-producers.md` states these rules; this module holds the code to them."""

import json

import pytest

from backend.backend.common.addonConstants import SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID
from backend.backend.common.workflows import systemPipelines
from backend.backend.handlers.addon.assetDataCatalog import catalogLaunch, dataCatalogFileRouting
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogFileRouting import Ignore, RemoveFile
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogKeys import source_key
from backend.tests.handlers.addon.assetDataCatalog.dataCatalogSubscriberHarness import (
    UPLOAD_STAMP, archive_object, invoke_file_sync, put_object, route, s3_event, seed_data_catalog_asset,
    seed_file_record, seed_table_record, sent_messages, set_index_ready, stamp)

pytestmark = pytest.mark.unit


def test_pc02_bucket_sync_created_asset_is_not_catalogued(data_catalog_env):
    seed_data_catalog_asset(capabilities=(), state=None)                  # bucket sync applies no capability
    v = put_object("a1/x.csv", b"x", stamp("direct"))
    assert route(s3_event("ObjectCreated:Put", "a1/x.csv", v)).actions == [Ignore("assetNotIndexable")]


def test_pc03_unstamped_direct_write_requests_the_assets_batched_run(data_catalog_env):
    v = put_object("a1/x.csv", b"x", {})                                  # no stamp at all: bound by the resolver
    invoke_file_sync([s3_event("ObjectCreated:Put", "a1/x.csv", v)])
    # Per-asset micro-batching: an upload joins the asset's waiting whole-asset run, never a run of its own.
    assert [(m["reason"], m["relativeFileKey"]) for m in sent_messages()] == [("coalesced", "/")]


def test_pc03_producer_written_catalog_stamp_is_never_catalogued(data_catalog_env):
    v = put_object("a1/x.csv", b"x", stamp("workflowExecution", SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID))
    assert route(s3_event("ObjectCreated:Put", "a1/x.csv", v)).actions == [Ignore("catalogSelfWrite")]
    invoke_file_sync([s3_event("ObjectCreated:Put", "a1/x.csv", v)])
    assert sent_messages() == []


def test_pc04_cross_region_bucket_is_dropped(data_catalog_env, mocker):
    mocker.patch.object(dataCatalogFileRouting, "bucket_region_for_name", return_value="eu-west-1")
    assert route(s3_event("ObjectCreated:Put", "a1/x.csv", "v1")).actions == [Ignore("crossRegionBucket")]


def test_pc05_removal_under_a_root_the_location_index_does_not_cover_is_unbound(data_catalog_env):
    seed_data_catalog_asset(asset="c1", root_key="data/c1/", indexed=False)
    set_index_ready(False)
    put_object("data/c1/x.csv", b"x", {})
    marker = archive_object("data/c1/x.csv")
    removal = s3_event("ObjectRemoved:DeleteMarkerCreated", "data/c1/x.csv", marker)
    assert route(removal).actions == [Ignore("unboundKey")]               # no stamp on a removal; "data" names no asset
    seed_data_catalog_asset(asset="c1", root_key="data/c1/")
    set_index_ready(True)                                                 # the assetLocationIndex step ran
    d = route(removal)
    assert (d.asset_id, d.actions) == ("c1", [RemoveFile("/x.csv", True)])


@pytest.mark.parametrize("key", ["a1/preview/x.csv", "a1/x.previewFile.png", "a1/folder/",
                                 "temp-uploads/0123456789ab/a1/x.csv"])
def test_pc06_naming_rules_skip_the_key(data_catalog_env, key):
    assert route(s3_event("ObjectCreated:Put", key, "v1")).actions == [Ignore("pathSkip")]


def test_pc06_init_is_skipped_in_a_derived_asset_folder_and_is_a_file_elsewhere(data_catalog_env):
    v = put_object("a1/run/init", b"", UPLOAD_STAMP)                      # a1/ is the folder the registration derives
    assert route(s3_event("ObjectCreated:Put", "a1/run/init", v)).actions == [Ignore("pathSkip")]
    seed_data_catalog_asset(asset="c1", root_key="data/c1/")              # a stored location that is not derived
    w = put_object("data/c1/run/init", b"x", UPLOAD_STAMP)
    [a] = route(s3_event("ObjectCreated:Put", "data/c1/run/init", w)).actions
    assert (a.relative_file_key, a.version_id, a.reason) == ("/run/init", w, "upload")


def test_pc06_file_with_an_empty_folder_name_is_not_cataloged(data_catalog_env):
    v = put_object("a1/data//x.csv", b"x", UPLOAD_STAMP)
    invoke_file_sync([s3_event("ObjectCreated:Put", "a1/data//x.csv", v)])
    assert route(s3_event("ObjectCreated:Put", "a1/data//x.csv", v)).actions == [Ignore("emptySegment")]
    assert sent_messages() == []


def test_pc08_a_burst_of_uploads_is_one_batched_run(data_catalog_env):
    invoke_file_sync([s3_event("ObjectCreated:Put", f"a1/f{i:02d}.csv",
                               put_object(f"a1/f{i:02d}.csv", b"x", UPLOAD_STAMP)) for i in range(21)])
    assert [(m["relativeFileKey"], m["reason"]) for m in sent_messages()] == [("/", "coalesced")]


def test_pc08_deletion_removes_without_a_whole_asset_run(data_catalog_env, prune_stub):
    events = []
    for i in range(30):
        k = f"a1/d{i:02d}.csv"
        put_object(k, b"x", UPLOAD_STAMP)
        events.append(s3_event("ObjectRemoved:DeleteMarkerCreated", k, archive_object(k)))
    invoke_file_sync(events, records_per_message=10)
    assert [len(p["relativeFileKeys"]) for p in prune_stub.payloads] == [30] and sent_messages() == []


def test_pc09_user_schema_edit_replans_and_run_folder_write_is_repaired(data_catalog_env):
    v = put_object("a1/.vams-catalog/schema.json", json.dumps({"schemaVersion": 1, "tables": []}).encode(), UPLOAD_STAMP)
    folder = seed_table_record("t", "aaaaaaaaaaaa")
    seed_file_record("/x.csv", "v1", ("t",))
    part = f"{folder}part-{source_key('/x.csv')}-00000.parquet"
    invoke_file_sync([s3_event("ObjectCreated:Put", part, put_object(part, b"p", UPLOAD_STAMP)),   # before the
                      s3_event("ObjectCreated:Put", "a1/.vams-catalog/schema.json", v)])  # pending run absorbs launches
    assert sorted((m["relativeFileKey"], m["reason"]) for m in sent_messages()) == [
        ("/", "schemaChange"), ("/x.csv", "catalogEdit")]


def test_pc09_other_catalog_paths_are_ignored(data_catalog_env):
    v = put_object("a1/.vams-catalog/readme.md", b"r", UPLOAD_STAMP)
    assert route(s3_event("ObjectCreated:Put", "a1/.vams-catalog/readme.md", v)).actions == [Ignore("otherCatalogPathEvent")]


def test_pc11_catalog_runs_carry_the_add_on_system_trigger(data_catalog_env):
    v = put_object("a1/x.csv", b"x", UPLOAD_STAMP)
    s = put_object("a1/.vams-catalog/schema.json", b"{not json", UPLOAD_STAMP)
    invoke_file_sync([s3_event("ObjectCreated:Put", "a1/x.csv", v),
                      s3_event("ObjectCreated:Put", "a1/.vams-catalog/schema.json", s)])
    sent = sent_messages()
    # The upload records the asset's waiting run; the schema change joins it (the run plans with the current schema).
    assert sorted((m["relativeFileKey"], m["reason"]) for m in sent) == [("/", "coalesced")]
    assert [m for m in sent if "triggerType" in m] == []                  # the launcher marks every run
    assert catalogLaunch.ASSET_DATA_CATALOG_SYSTEM_TRIGGER == "System-AssetDataCatalog"
    assert systemPipelines.is_system_trigger(catalogLaunch.ASSET_DATA_CATALOG_SYSTEM_TRIGGER)
    assert not systemPipelines.is_system_trigger("File-Upload")           # control: a public stored value


DATA_CATALOGUED = "dataCatalogued"


def test_pc02_bucket_sync_create_names_no_capability_list():
    """`create_new_asset` builds its request without `assetCapabilities` and calls `create_asset`, so the create
    path resolves the database's default list (the maintainer ruling). The source is read, not imported, because the
    handler's imports need the Lambda layout."""
    import ast
    import pathlib
    source = (pathlib.Path(__file__).parents[4] / "backend" / "handlers" / "indexing" / "sqsBucketSync.py").read_text()
    [function] = [n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == "create_new_asset"]
    calls = [n for n in ast.walk(function) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)]
    [request] = [c for c in calls if c.func.id == "CreateAssetRequestModel"]
    assert "assetCapabilities" not in {k.arg for k in request.keywords}
    assert any(c.func.id == "create_asset" for c in calls)


@pytest.mark.parametrize("default,expected", [([DATA_CATALOGUED], [DATA_CATALOGUED]), ([], [])])
def test_pc02_unlisted_create_stores_the_database_default(monkeypatch, default, expected):
    import common.assetCapabilities as caps
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("VAMS_AVAILABLE_ASSET_CAPABILITIES", DATA_CATALOGUED)
    database = {"databaseId": "db1", "allowedAssetCapabilities": [DATA_CATALOGUED],
                "defaultAssetCapabilities": default}
    bucket = {"bucketRegion": "us-east-1", "isVersioningEnabled": True}
    facts = {"location": "a1/", "isStored": True, "isDerived": True, "indexReady": True,
             "hasLocationAttributes": True, "coOwners": [], "pendingMove": False}
    assert caps.resolve_create_capabilities(None, database, bucket, True, expected_root="a1/",
                                            location_facts=facts) == expected
