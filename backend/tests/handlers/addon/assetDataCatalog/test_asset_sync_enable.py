# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Asset Data Catalog asset reconciler's enable half: first enable, re-registration after a removal,
an archive or a new Glue database, the pre-flight, the empty-asset probe and the lease.

The world is ``assetSyncWorld``: moto tables for the asset, catalog-state, execution-input and bucket tables, and
``MagicMock`` Glue, S3, SQS and Lambda clients.
"""

import copy
import io
import json
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

from backend.backend.handlers.addon.assetDataCatalog import (  # noqa: F401 - imported at collection, as the shells do
    assetDataCatalogAssetSync, dataCatalogFileRouting, dataCatalogKeys, dataCatalogState)
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogCoverageDiff import CoverageResult
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogPreflight import PreflightResult
from backend.tests.handlers.addon.assetDataCatalog import assetSyncWorld as w

pytestmark = pytest.mark.unit

ROOT = "assets/a1/"
SCHEMA = {"schemaVersion": 1, "tables": [{
    "name": "imu", "source": "extract", "location": "bag/", "format": "mcap", "match": ["bag/*.mcap"],
    "columns": [{"name": "t_ns", "type": "bigint", "nullable": False, "description": "", "role": "eventTime"}]}]}
LAUNCHER_URL = "https://sqs.us-east-1.amazonaws.com/123456789012/test-launcher"
NOTHING_LAUNCHED = CoverageResult("ran", 0, False, 0, 0, [], False)


def deliver(world, *bodies):
    context = MagicMock(aws_request_id="r1", get_remaining_time_in_millis=MagicMock(return_value=900_000))
    return world.module.lambda_handler(w.event_of(*bodies), context)


def failed_ids(response):
    return [item["itemIdentifier"] for item in response["batchItemFailures"]]


def error(code):
    return ClientError({"Error": {"Code": code, "Message": "x"}}, "Op")


def page(*keys, truncated=False, token=None):
    body = {"Contents": [{"Key": key} for key in keys], "IsTruncated": truncated}
    if token:
        body["NextContinuationToken"] = token
    return body


class S3:
    """Scripted S3 answers of one test."""

    def __init__(self, world):
        self.world = world
        self.listing = [page(ROOT, ROOT + "raw/x.csv")]  # a folder marker and one live file
        self.schema_state = "live"
        self.schema_body = json.dumps(SCHEMA).encode()
        self.index_part_current = True
        s3 = world.s3
        s3.list_objects_v2.side_effect = self._list
        s3.list_object_versions.side_effect = self._versions
        s3.get_object.side_effect = lambda **kwargs: {"Body": io.BytesIO(self.schema_body)}
        s3.head_object.side_effect = self._head
        self._pages = None

    def _list(self, **kwargs):
        if self._pages is None:
            self._pages = iter(self.listing)
        return next(self._pages)

    def _versions(self, **kwargs):
        key = kwargs["Prefix"]
        if self.schema_state == "live":
            return {"Versions": [{"Key": key, "IsLatest": True}], "IsTruncated": False}
        if self.schema_state == "archived":
            return {"DeleteMarkers": [{"Key": key, "IsLatest": True}], "Versions": [{"Key": key, "IsLatest": False}],
                    "IsTruncated": False}
        return {"IsTruncated": False}

    def _head(self, **kwargs):
        if not self.index_part_current:
            raise error("404")
        return {}


@pytest.fixture
def enable(asset_sync, monkeypatch):
    """The world of an asset that has the capability, a bucket registration and a folder location."""
    world = asset_sync
    world.seed_registration()
    world.seed_asset(bucketId="b1", assetLocation={"Key": ROOT})
    monkeypatch.setattr(world.module, "run_preflight", MagicMock(return_value=PreflightResult(True, None)))
    monkeypatch.setattr(world.module, "run_coverage_diff", MagicMock(return_value=NOTHING_LAUNCHED))
    world.script = S3(world)
    monkeypatch.setenv("ASSET_DATA_CATALOG_LAUNCHER_QUEUE_URL", LAUNCHER_URL)
    return world


def launches(world):
    """The launch messages sent to the launcher queue: ``(reason, runId)``."""
    sent = []
    for call in world.sqs.send_message.call_args_list:
        if call.kwargs["QueueUrl"] == LAUNCHER_URL:
            body = json.loads(call.kwargs["MessageBody"])
            sent.append((body["reason"], body["runId"]))
    return sent


def seed_catalogued(world, state="deregistered", schema_hash=None, generation=5, **record):
    """An asset that was catalogued before: the record, ``file_index`` and one table with its stored input."""
    schema_hash = schema_hash or dataCatalogKeys.schema_hash(SCHEMA)
    world.seed_record(state=state, generation=generation, schemaHash=schema_hash, **record)
    world.seed_table("file_index")
    world.seed_table("imu", glue_table_input=world.table_input("imu"))


# ---------------------------------------------------------------------------------------------------------------
# First enable and the pre-flight
# ---------------------------------------------------------------------------------------------------------------

def test_first_enable_writes_enabling_with_the_catalog_keys(enable):
    enable.script.listing = [page(ROOT + "raw/x.csv")]
    assert enable.module.reconcile_asset("db1", "a1") == "launched"
    record = enable.record()
    assert record["state"] == "enabling" and record["generation"] == 1
    assert record["databaseId"] == "db1" and record["assetId"] == "a1"
    assert record["catalogedDatabaseId"] == "db1" and record["allListPartition"] == "assetCatalog"
    assert record["dbKey"] == enable.db_key() and record["assetKey"] == enable.asset_key()
    assert record["catalogInstanceId"] == "2026-01-01T00:00:00Z"


def test_a_new_record_asks_the_sweep_for_a_coverage_diff_to_catch_a_first_unbound_upload(enable):
    enable.script.listing = [page(ROOT + "raw/x.csv")]
    enable.module.reconcile_asset("db1", "a1")
    assert enable.record()["coverageCheckDue"] is True


def test_a_re_enabled_record_does_not_set_the_coverage_flag(enable):
    seed_catalogued(enable)
    enable.module.reconcile_asset("db1", "a1")
    assert "coverageCheckDue" not in enable.record()


def test_the_first_write_loses_a_race_with_a_concurrent_record(enable, monkeypatch):
    """The record appears between the read and the conditional put: the put is refused and the pass reads again."""
    real = dataCatalogState.get_asset_record
    calls = []

    def racing(table, database_id, asset_id):
        calls.append(1)
        if len(calls) == 1:
            enable.seed_record(state="enabling", generation=1,
                               catalogInstanceId="2026-01-01T00:00:00Z", catalogedDatabaseId="db1",
                               allListPartition="assetCatalog")
            return None
        return real(table, database_id, asset_id)

    monkeypatch.setattr(dataCatalogState, "get_asset_record", racing)
    enable.script.listing = [page(ROOT + "raw/x.csv")]
    assert enable.module.reconcile_asset("db1", "a1") == "launched"
    assert enable.record()["generation"] == 1 and len(calls) >= 2


def test_preflight_conflict_keeps_enabling_with_failure_reason(enable):
    enable.module.run_preflight.return_value = PreflightResult(False, "catalogFolderConflict")
    assert enable.module.reconcile_asset("db1", "a1") == "preflightFailed"
    record = enable.record()
    assert record["state"] == "enabling" and record["failureReason"] == "DataCatalogFolderConflict"
    assert launches(enable) == []


def test_a_cleared_conflict_removes_the_failure_reason(enable):
    enable.module.run_preflight.return_value = PreflightResult(False, "catalogFolderConflict")
    enable.module.reconcile_asset("db1", "a1")
    enable.module.run_preflight.return_value = PreflightResult(True, None)
    enable.script.listing = [page(ROOT + "raw/x.csv")]
    assert enable.module.reconcile_asset("db1", "a1") == "launched"
    record = enable.record()
    assert "failureReason" not in record and "failureDetail" not in record and record["generation"] == 1


def test_a_conflict_records_the_count_of_items_and_no_name_as_the_failure_detail(enable):
    enable.module.run_preflight.return_value = PreflightResult(False, "catalogFolderConflict", None, 8)
    assert enable.module.reconcile_asset("db1", "a1") == "preflightFailed"
    detail = enable.record()["failureDetail"]
    assert detail.startswith("8 objects in the asset's .vams-catalog/ folder are not catalog files.")
    assert "f0.txt" not in detail and ".txt" not in detail
    # The same refusal again leaves the record as it is; another refusal replaces the text.
    enable.module.reconcile_asset("db1", "a1")
    assert enable.record()["failureDetail"] == detail
    enable.module.run_preflight.return_value = PreflightResult(False, "catalogFolderConflict", None, 1)
    enable.module.reconcile_asset("db1", "a1")
    assert enable.record()["failureDetail"].startswith("1 object in the asset's .vams-catalog/ folder is not a catalog file.")
    enable.module.run_preflight.return_value = PreflightResult(True, None)
    enable.script.listing = [page(ROOT + "raw/x.csv")]
    enable.module.reconcile_asset("db1", "a1")
    assert "failureDetail" not in enable.record()


def test_preflight_validator_is_the_backend_schema_parser(enable):
    enable.script.listing = [page(ROOT + "raw/x.csv")]
    enable.module.reconcile_asset("db1", "a1")
    validator = enable.module.run_preflight.call_args.args[3]
    assert validator(json.dumps(SCHEMA).encode()) is True
    assert validator(b"{") is False
    enable.module.run_preflight.assert_called_once()
    assert enable.module.run_preflight.call_args.args[1:3] == ("bkt", ROOT)


def test_no_tables_and_no_files_enables_without_a_run(enable):
    enable.script.listing = [page(ROOT, ROOT + "raw/")]
    assert enable.module.reconcile_asset("db1", "a1") == "enabledEmpty"
    assert enable.record()["state"] == "enabled" and enable.record()["generation"] == 2
    assert launches(enable) == []


def test_markers_on_the_first_page_and_a_file_on_the_second_launch_capability_enabled(enable):
    enable.script.listing = [page(ROOT, ROOT + "raw/", truncated=True, token="t1"), page(ROOT + "raw/x.csv")]
    assert enable.module.reconcile_asset("db1", "a1") == "launched"
    assert [reason for reason, _ in launches(enable)] == ["capabilityEnabled"]
    assert enable.record()["state"] == "enabling"
    calls = enable.s3.list_objects_v2.call_args_list
    assert len(calls) == 2
    assert all(c.kwargs["Prefix"] == ROOT and c.kwargs["MaxKeys"] == 1000 for c in calls)
    assert "ContinuationToken" not in calls[0].kwargs and calls[1].kwargs["ContinuationToken"] == "t1"


class _Nested:
    def __init__(self, held=()):
        self.held = held

    def holder(self, key):
        return next((location for location in self.held if key.startswith(location)), None)


def test_probe_skips_excluded_and_catalog_keys(enable):
    enable.script.listing = [page(ROOT + "raw/x.previewFile.png", ROOT + ".vams-catalog/schema.json")]
    assert enable.module._asset_has_files(enable.s3, "bkt", ROOT, _Nested()) is False
    enable.script._pages = None
    enable.script.listing = [page(ROOT + "raw/x.previewFile.png", ROOT + ".vams-catalog/schema.json", ROOT + "raw/x.csv")]
    assert enable.module._asset_has_files(enable.s3, "bkt", ROOT, _Nested()) is True


def test_probe_skips_nested_and_empty_segment_keys(enable):
    keys = [ROOT + "sub/x.csv", ROOT + "/y.csv"]
    enable.script.listing = [page(*keys)]
    assert enable.module._asset_has_files(enable.s3, "bkt", ROOT, _Nested((ROOT + "sub/",))) is False
    enable.script._pages = None
    enable.script.listing = [page(*keys, ROOT + "raw/x.csv")]
    assert enable.module._asset_has_files(enable.s3, "bkt", ROOT, _Nested((ROOT + "sub/",))) is True


def test_probe_stops_at_the_first_file(enable):
    enable.script.listing = [page(ROOT + "a.csv", truncated=True, token="t"), page(ROOT + "b.csv")]
    assert enable.module._asset_has_files(enable.s3, "bkt", ROOT, _Nested()) is True
    assert enable.s3.list_objects_v2.call_count == 1


def test_a_pending_whole_asset_run_is_absorbed(enable):
    enable.seed_record(state="enabling", generation=1, catalogInstanceId="2026-01-01T00:00:00Z",
                       pendingWholeAssetRunId="r0", pendingWholeAssetReason="capabilityEnabled")
    enable.script.listing = [page(ROOT + "raw/x.csv")]
    assert enable.module.reconcile_asset("db1", "a1") == "absorbed"
    assert launches(enable) == [] and enable.record()["state"] == "enabling" and enable.record()["generation"] == 1
    # nothing was listed, checked or registered again while the run is on its way
    assert not enable.s3.list_objects_v2.called and not enable.module.run_preflight.called
    assert not enable.glue.create_table.called


def test_an_enabling_record_with_a_failure_is_checked_again_even_with_a_pending_run(enable):
    enable.seed_record(state="enabling", generation=1, catalogInstanceId="2026-01-01T00:00:00Z",
                       pendingWholeAssetRunId="r0", pendingWholeAssetReason="capabilityEnabled",
                       failureReason="DataCatalogFolderConflict")
    enable.script.listing = [page(ROOT + "raw/x.csv")]
    enable.module.reconcile_asset("db1", "a1")
    assert enable.module.run_preflight.called and "failureReason" not in enable.record()


def test_a_run_recorded_for_another_glue_database_does_not_absorb_the_new_one(enable):
    """The pending marker names a run of the deleted database; the new instance id clears it and sends a new run."""
    enable.seed_record(state="enabling", generation=1, catalogInstanceId="2025-01-01T00:00:00Z",
                       pendingWholeAssetRunId="r0", pendingWholeAssetReason="capabilityEnabled",
                       pendingSince="2026-11-07T09:00:00Z", plannedAt="2026-11-07T09:00:01Z")
    enable.script.listing = [page(ROOT + "raw/x.csv")]
    assert enable.module.reconcile_asset("db1", "a1") == "launched"
    record = enable.record()
    assert record["catalogInstanceId"] == "2026-01-01T00:00:00Z" and "plannedAt" not in record
    assert [reason for reason, _ in launches(enable)] == ["capabilityEnabled"]
    assert record["pendingWholeAssetRunId"] == launches(enable)[0][1] != "r0"


def test_a_lost_launch_message_is_sent_again_while_the_record_is_enabling(enable):
    """The marker was recorded and the send failed; the redelivery finds an old marker and sends the launch."""
    enable.seed_record(state="enabling", generation=1, catalogInstanceId="2026-01-01T00:00:00Z",
                       pendingWholeAssetRunId="r0", pendingWholeAssetReason="capabilityEnabled",
                       pendingSince=w.iso_at(w.NOW - 600))
    assert enable.module.reconcile_asset("db1", "a1") == "absorbed"
    assert launches(enable) == [("capabilityEnabled", "r0")]
    assert enable.record()["generation"] == 1


def test_a_fresh_pending_marker_is_not_sent_twice(enable):
    enable.seed_record(state="enabling", generation=1, catalogInstanceId="2026-01-01T00:00:00Z",
                       pendingWholeAssetRunId="r0", pendingWholeAssetReason="capabilityEnabled",
                       pendingSince=w.iso_at(w.NOW - 10))
    assert enable.module.reconcile_asset("db1", "a1") == "absorbed"
    assert launches(enable) == []


def test_a_planned_run_is_not_sent_again(enable):
    enable.seed_record(state="enabling", generation=1, catalogInstanceId="2026-01-01T00:00:00Z",
                       pendingWholeAssetRunId="r0", pendingWholeAssetReason="capabilityEnabled",
                       pendingSince=w.iso_at(w.NOW - 600), plannedAt=w.iso_at(w.NOW - 500))
    assert enable.module.reconcile_asset("db1", "a1") == "absorbed"
    assert launches(enable) == []


def test_a_pending_run_absorbing_a_send_with_a_lost_message_is_sent_again(enable):
    """The record has no failure and another instance is not involved, but the pending run is old and unplanned:
    a send through ``send_whole_asset_run`` that is absorbed sends the pending launch too."""
    seed_catalogued(enable, state="deregistered")
    enable.script.schema_state = "archived"
    enable.state_table.update_item(
        Key=dataCatalogState.catalog_state_key("db1", "a1", "ASSET"),
        UpdateExpression="SET pendingWholeAssetRunId = :r, pendingWholeAssetReason = :why, pendingSince = :s",
        ExpressionAttributeValues={":r": "keep", ":why": "reconcile", ":s": w.iso_at(w.NOW - 600)})
    # the marker of a removed asset is cleared by the enabling write, so the new run is the one that is sent
    assert enable.module.reconcile_asset("db1", "a1") == "launched"
    assert [reason for reason, _ in launches(enable)] == ["reconcile"] and launches(enable)[0][1] != "keep"


def test_enable_on_a_database_and_asset_layout_uses_the_stored_root(enable):
    enable.seed_registration("b2", "bkt2", "team1/", assetLayout="{databaseId}/{assetId}")
    enable.seed_asset("dbA", "a9", bucketId="b2", assetLocation={"Key": "team1/dbA/a9/"})
    enable.script.listing = [page("team1/dbA/a9/raw/x.csv")]
    assert enable.module.reconcile_asset("dbA", "a9") == "launched"
    assert enable.module.run_preflight.call_args.args[1:3] == ("bkt2", "team1/dbA/a9/")
    assert enable.s3.list_objects_v2.call_args.kwargs["Prefix"] == "team1/dbA/a9/"


@pytest.mark.parametrize("registration", [{"retired": True}, {"source": "runtime", "status": "disabled"}, None])
def test_disconnected_registration_is_skipped(enable, registration):
    if registration is None:
        enable.seed_asset(bucketId="nobucket", assetLocation={"Key": ROOT})
    else:
        enable.seed_registration(**registration)
    response = deliver(enable, w.reconcile_body())
    record = enable.record()
    assert record["state"] == "enabling" and "failureReason" not in record
    assert response["batchItemFailures"] == []
    assert not enable.module.run_preflight.called and not enable.s3.list_objects_v2.called
    assert launches(enable) == [] and not enable.glue.create_table.called


def test_a_connected_registration_reaches_the_preflight(enable):
    enable.script.listing = [page(ROOT + "raw/x.csv")]
    enable.module.reconcile_asset("db1", "a1")
    assert enable.module.run_preflight.called


@pytest.mark.parametrize("location", [{"Key": "assets/a1"}, None])
def test_a_row_without_a_folder_location_is_not_enabled(enable, location):
    attrs = {"assetLocation": location} if location else {}
    enable.seed_asset(bucketId="b1", **attrs)
    assert enable.module.reconcile_asset("db1", "a1") == "locationNotSupported"
    record = enable.record()
    assert record["state"] == "enabling" and record["failureReason"] == "DataCatalogAssetLocationNotSupported"
    assert not enable.module.run_preflight.called


# ---------------------------------------------------------------------------------------------------------------
# Re-registration
# ---------------------------------------------------------------------------------------------------------------

def test_unchanged_catalog_reregisters_the_tables_and_the_partition(enable):
    seed_catalogued(enable)
    assert enable.module.reconcile_asset("db1", "a1") == "reregistered"
    expected = enable.table_input("imu")
    enable.glue.create_table.assert_called_once_with(DatabaseName="test_asset_data_catalog", TableInput=expected)
    partition = enable.glue.batch_create_partition.call_args.kwargs
    assert partition["TableName"] == "file_index"
    entry = partition["PartitionInputList"][0]
    assert entry["Values"] == [enable.db_key(), enable.asset_key()]
    descriptor = entry["StorageDescriptor"]
    assert descriptor["Location"] == "s3://bkt/assets/a1/.vams-catalog/tables/file_index/0123456789ab/"
    assert descriptor["InputFormat"] == "in" and descriptor["Columns"] == [{"Name": "c", "Type": "string"}]
    record = enable.record()
    assert "commitLeaseOwner" not in record, "the lease is released"
    assert record["state"] == "enabled" and record["generation"] == 7   # enabling (6), then enabled (7)
    assert launches(enable) == []                                       # SC-04: nothing changed, no run


def test_reregistration_runs_the_coverage_diff_once_on_the_stored_root_and_launches_nothing_itself(enable):
    seed_catalogued(enable)
    assert enable.module.reconcile_asset("db1", "a1") == "reregistered"
    [call] = enable.module.run_coverage_diff.call_args_list
    context = call.args[0]
    assert call.args[1:] == ("db1", "a1", ROOT)
    assert context.launch_ctx.queue_url == LAUNCHER_URL and context.prune_function_name == "assetDataCatalogPrune"
    assert (context.asset_table, context.bucket_table, context.state_table) == (
        enable.asset_table, enable.bucket_table, enable.state_table)
    assert launches(enable) == [] and not enable.glue.delete_table.called
    assert enable.record()["state"] == "enabled"


def test_reregistration_diff_runs_after_the_lease_is_released(enable):
    seed_catalogued(enable)
    seen = []
    enable.module.run_coverage_diff.side_effect = lambda *args: seen.append("commitLeaseOwner" in enable.record()) \
        or NOTHING_LAUNCHED
    enable.module.reconcile_asset("db1", "a1")
    assert seen == [False]


def test_reregistration_with_a_failing_diff_stays_enabling_and_is_redelivered(enable):
    seed_catalogued(enable)
    enable.module.run_coverage_diff.side_effect = RuntimeError("prune is down")
    assert failed_ids(deliver(enable, w.reconcile_body())) == ["m1"]
    assert enable.record()["state"] == "enabling" and "commitLeaseOwner" not in enable.record()


def test_reregistration_whose_prune_call_fails_enables_the_asset_and_is_not_redelivered(enable):
    """The diff left its retry signal, so failing the message would only repeat the same prune call."""
    from backend.backend.handlers.addon.assetDataCatalog.dataCatalogFileRouting import PruneInvokeError
    seed_catalogued(enable)
    enable.module.run_coverage_diff.side_effect = PruneInvokeError("timed out")
    assert failed_ids(deliver(enable, w.reconcile_body())) == []
    assert enable.record()["state"] == "enabled" and launches(enable) == []


def test_reregistration_of_an_asset_too_large_for_a_diff_falls_back_to_the_whole_asset_run(enable):
    """More keys than one diff reads must not fail the message for ever."""
    from backend.backend.handlers.addon.assetDataCatalog.dataCatalogCoverageDiff import CoverageListingTooLargeError
    seed_catalogued(enable)
    enable.module.run_coverage_diff.side_effect = CoverageListingTooLargeError("big")
    assert failed_ids(deliver(enable, w.reconcile_body())) == []
    assert [reason for reason, _ in launches(enable)] == ["reconcile"] and enable.record()["state"] == "enabling"


def test_d13_the_off_then_on_sequence_ends_with_a_status_a1_calls_ready_and_no_run(enable):
    """The add-on was switched off and on: the record was committed into the old Glue database (created 2026-01-01
    in this world is the NEW one). Before the reconcile the status route says building; after the re-registration that started no
    run it says ready, and it says building again while the tables are not registered."""
    old = "2025-06-01T00:00:00Z"
    new_database = "2026-01-01T00:00:00Z"
    seed_catalogued(enable, state="enabled", catalogInstanceId="2025-01-01T00:00:00Z", lastCatalogCompletedAt=old)

    def status():
        return dataCatalogState.catalog_status(enable.record(), True, now_epoch=w.NOW,
                                               database_created_at=new_database)

    assert status() == "building"
    assert enable.module.reconcile_asset("db1", "a1") == "reregistered"
    record = enable.record()
    assert record["state"] == "enabled" and record["lastCatalogCompletedAt"] == old and launches(enable) == []
    assert record["tablesRegisteredAt"] >= new_database and enable.glue.create_table.call_count == 1
    assert status() == "ready"


def test_d13_a_re_registration_that_could_not_register_leaves_a1_building(enable):
    seed_catalogued(enable, state="enabled", catalogInstanceId="2025-01-01T00:00:00Z",
                    lastCatalogCompletedAt="2025-06-01T00:00:00Z")
    enable.glue.create_table.side_effect = RuntimeError("glue down")
    assert failed_ids(deliver(enable, w.reconcile_body())) == ["m1"]
    record = enable.record()
    assert "tablesRegisteredAt" not in record and record["state"] == "enabling"
    assert dataCatalogState.catalog_status(record, True, now_epoch=w.NOW,
                                           database_created_at="2026-01-01T00:00:00Z") == "building"


@pytest.mark.parametrize("code", ["AccessDeniedException", "TooManyRequestsException", "ServiceException"])
def test_d12_any_client_error_of_the_prune_invoke_follows_the_round_2_path(enable, code):
    """The real ``invoke_prune`` on a Lambda client whose invoke answers with ``code`` (the call the diff makes):
    asset sync enables the asset and does not redeliver the message."""
    def diff_that_calls_prune(context, database_id, asset_id, asset_root):
        dataCatalogFileRouting.invoke_prune(context.lambda_client, context.prune_function_name,
                                            {"operation": "removeFiles", "databaseId": database_id,
                                             "assetId": asset_id, "relativeFileKeys": [], "tableNames": []})

    seed_catalogued(enable)
    enable.module.run_coverage_diff = diff_that_calls_prune
    enable.lambda_client.invoke.side_effect = error(code)
    assert failed_ids(deliver(enable, w.reconcile_body())) == []
    assert enable.record()["state"] == "enabled" and "tablesRegisteredAt" in enable.record()


@pytest.mark.parametrize("code", ["AccessDeniedException", "TooManyRequestsException", "ServiceException"])
def test_d12_invoke_prune_turns_every_client_error_into_a_prune_invoke_error_naming_the_code(code):
    client = MagicMock()
    client.invoke.side_effect = error(code)
    with pytest.raises(dataCatalogFileRouting.PruneInvokeError, match=code):
        dataCatalogFileRouting.invoke_prune(client, "prune", {"operation": "removeFiles"})


def test_the_deregistered_index_attribute_is_set_on_removal_and_removed_on_enable(enable):
    """The sparse index the sweep queries holds a record only while it is deregistering or deregistered."""
    seed_catalogued(enable, state="enabled", catalogInstanceId="2026-01-01T00:00:00Z")
    enable.seed_asset(bucketId="b1", assetLocation={"Key": ROOT}, capabilities=[])
    enable.module.reconcile_asset("db1", "a1")
    record = enable.record()
    assert record["state"] == "deregistered" and record["deregisteredListPartition"] == "assetDeregistered"
    assert "allListPartition" not in record
    enable.seed_asset(bucketId="b1", assetLocation={"Key": ROOT})
    enable.module.reconcile_asset("db1", "a1")
    record = enable.record()
    assert "deregisteredListPartition" not in record and record["allListPartition"] == "assetCatalog"


def test_the_lease_is_taken_before_glue_and_released_after(enable, monkeypatch):
    seed_catalogued(enable)
    order = []
    real_acquire, real_release = dataCatalogState.acquire_commit_lease, dataCatalogState.release_commit_lease

    def acquire(*args):
        order.append("acquire")
        return real_acquire(*args)

    def release(*args):
        order.append("release")
        return real_release(*args)

    monkeypatch.setattr(dataCatalogState, "acquire_commit_lease", acquire)
    monkeypatch.setattr(dataCatalogState, "release_commit_lease", release)
    enable.glue.create_table.side_effect = lambda **kwargs: order.append("create")
    enable.glue.batch_create_partition.side_effect = lambda **kwargs: order.append("partition") or {"Errors": []}
    enable.module.reconcile_asset("db1", "a1")
    assert order == ["acquire", "create", "partition", "release"]


def test_lease_held_is_waited_out_with_a_delayed_message(enable):
    """A long commit keeps the lease past the queue's five receives; the record is acknowledged and the
    asset's reconcile body is sent again with a delay, so it never reaches the dead-letter queue."""
    seed_catalogued(enable, commitLeaseOwner="commit-1", commitLeaseExpiresAt=w.NOW + 600)
    response = deliver(enable, w.reconcile_body())
    assert failed_ids(response) == []
    assert not enable.glue.create_table.called and launches(enable) == []
    assert enable.record()["commitLeaseOwner"] == "commit-1", "the other owner's lease is not released"
    resent = [c for c in enable.sqs.send_message.call_args_list if "AssetSyncQueue" in c.kwargs["QueueUrl"]
              or c.kwargs["QueueUrl"].endswith("test-asset-sync")]
    assert len(resent) == 1 and resent[0].kwargs["DelaySeconds"] == 300
    assert json.loads(resent[0].kwargs["MessageBody"]) == {
        "eventSource": "vams:reconcile", "reconcileType": "asset", "databaseId": "db1", "assetId": "a1",
        "leaseWaits": 1}
    assert enable.module.reconcile_asset("db1", "a1") == "leaseHeld"


def test_lease_held_waits_are_counted_and_bounded(enable):
    seed_catalogued(enable, commitLeaseOwner="commit-1", commitLeaseExpiresAt=w.NOW + 600)
    body = json.dumps({"eventSource": "vams:reconcile", "reconcileType": "asset", "databaseId": "db1",
                       "assetId": "a1", "leaseWaits": 19})
    assert failed_ids(deliver(enable, body)) == []
    assert json.loads(enable.sqs.send_message.call_args.kwargs["MessageBody"])["leaseWaits"] == 20
    enable.sqs.send_message.reset_mock()
    body = json.dumps({"eventSource": "vams:reconcile", "reconcileType": "asset", "databaseId": "db1",
                       "assetId": "a1", "leaseWaits": 20})
    assert failed_ids(deliver(enable, body)) == ["m1"]
    assert not enable.sqs.send_message.called


def test_a_stream_record_that_finds_the_lease_held_is_waited_out_too(enable):
    seed_catalogued(enable, commitLeaseOwner="commit-1", commitLeaseExpiresAt=w.NOW + 600)
    body = w.stream_body("INSERT", module=enable.module, new_image=w.capability_image(True))
    assert failed_ids(deliver(enable, body)) == []
    assert json.loads(enable.sqs.send_message.call_args.kwargs["MessageBody"])["leaseWaits"] == 1


def test_a_failure_in_glue_releases_the_lease(enable):
    seed_catalogued(enable)
    enable.glue.create_table.side_effect = error("InternalServiceException")
    with pytest.raises(ClientError):
        enable.module.reconcile_asset("db1", "a1")
    assert "commitLeaseOwner" not in enable.record()


def test_already_existing_glue_entities_are_accepted(enable):
    seed_catalogued(enable)
    enable.glue.create_table.side_effect = error("AlreadyExistsException")
    enable.glue.batch_create_partition.return_value = {"Errors": [{"ErrorDetail": {"ErrorCode": "AlreadyExistsException"}}]}
    assert enable.module.reconcile_asset("db1", "a1") == "reregistered"


def test_another_partition_error_fails_the_reregistration(enable):
    seed_catalogued(enable)
    enable.glue.batch_create_partition.return_value = {"Errors": [{"ErrorDetail": {"ErrorCode": "AccessDeniedException"}}]}
    with pytest.raises(RuntimeError):
        enable.module.reconcile_asset("db1", "a1")
    assert launches(enable) == [] and "commitLeaseOwner" not in enable.record()


def test_archived_catalog_launches_reconcile(enable):
    seed_catalogued(enable)
    enable.script.schema_state = "archived"
    enable.script.listing = [page(ROOT + "raw/x.csv")]
    assert enable.module.reconcile_asset("db1", "a1") == "launched"
    assert [reason for reason, _ in launches(enable)] == ["reconcile"] and not enable.glue.create_table.called


# ---------------------------------------------------------------------------------------------------------------
# An asset unarchived without its files (the folder marker and every file stay delete-marked)
# ---------------------------------------------------------------------------------------------------------------

def test_d11_an_asset_unarchived_without_its_files_is_enabled_empty_and_launches_nothing(enable):
    seed_catalogued(enable, deregisterCause="archived")
    enable.script.schema_state = "archived"
    enable.script.listing = [page()]  # the listing shows no current key: every object is delete-marked
    assert enable.module.reconcile_asset("db1", "a1") == "enabledEmpty"
    record = enable.record()
    assert record["state"] == "enabled" and "deregisterCause" not in record and "failureReason" not in record
    assert launches(enable) == [] and "pendingWholeAssetRunId" not in record
    assert not enable.glue.create_table.called
    # stored table rows with nothing registered in Glue: the status route reads this marker
    assert record["tablesNotRegisteredAt"] and not dataCatalogState.tables_are_registered(record)
    # the stored rows stay for the run a restored file starts
    assert {r["recordKey"] for r in enable.partition()} >= {"TABLE#file_index", "TABLE#imu"}


def test_d11_the_enabled_record_is_not_enabled_again_by_a_redelivery(enable):
    seed_catalogued(enable, deregisterCause="archived")
    enable.script.schema_state = "archived"
    enable.script.listing = [page()]
    enable.module.reconcile_asset("db1", "a1")
    generation = enable.record()["generation"]
    assert enable.module.reconcile_asset("db1", "a1") == "unchanged"
    assert enable.record()["generation"] == generation and launches(enable) == []


def test_d11_a_restored_file_makes_the_next_pass_launch_the_run(enable):
    seed_catalogued(enable, deregisterCause="archived")
    enable.script.schema_state = "archived"
    enable.script.listing = [page(ROOT, ROOT + "raw/")]  # only markers: nothing to read
    assert enable.module.reconcile_asset("db1", "a1") == "enabledEmpty"
    # a file is restored and the catalog files come back archived: a reconcile body finds a file to read
    enable.script._pages = None
    enable.script.listing = [page(ROOT + "raw/x.csv")]
    enable.state_table.update_item(
        Key=dataCatalogState.catalog_state_key("db1", "a1", "ASSET"), UpdateExpression="SET catalogInstanceId = :i",
        ExpressionAttributeValues={":i": "2025-01-01T00:00:00Z"})
    assert enable.module.reconcile_asset("db1", "a1") == "launched"
    assert [reason for reason, _ in launches(enable)] == ["reconcile"]


@pytest.mark.parametrize("case", ["unusable_row", "unreadable_schema", "schema_changed"])
def test_d11_every_whole_asset_launch_of_the_rows_branch_checks_for_a_file_first(enable, case):
    if case == "unusable_row":
        enable.seed_record(state="deregistered", generation=5, schemaHash=dataCatalogKeys.schema_hash(SCHEMA))
        enable.seed_table("file_index")
        enable.seed_table("imu")
    else:
        seed_catalogued(enable, schema_hash="0" * 64 if case == "schema_changed" else None)
        if case == "unreadable_schema":
            enable.script.schema_body = b"{"
    enable.script.listing = [page()]
    assert enable.module.reconcile_asset("db1", "a1") == "enabledEmpty"
    assert launches(enable) == [] and enable.record()["state"] == "enabled"


def test_d11_a_live_file_still_launches_the_reconcile_run(enable):
    seed_catalogued(enable)
    enable.script.schema_state = "archived"
    enable.script.listing = [page(ROOT + "raw/x.csv")]
    assert enable.module.reconcile_asset("db1", "a1") == "launched"
    assert [reason for reason, _ in launches(enable)] == ["reconcile"]


def test_a_missing_schema_file_launches_reconcile(enable):
    seed_catalogued(enable)
    enable.script.schema_state = "missing"
    assert enable.module.reconcile_asset("db1", "a1") == "launched"
    assert [reason for reason, _ in launches(enable)] == ["reconcile"]


def test_changed_schema_launches_schema_change(enable):
    seed_catalogued(enable, schema_hash="0" * 64)
    assert enable.module.reconcile_asset("db1", "a1") == "launched"
    assert [reason for reason, _ in launches(enable)] == ["schemaChange"] and not enable.glue.create_table.called


def test_an_unreadable_schema_launches_reconcile(enable):
    seed_catalogued(enable)
    enable.script.schema_body = b"{"
    assert enable.module.reconcile_asset("db1", "a1") == "launched"
    assert [reason for reason, _ in launches(enable)] == ["reconcile"]


def test_row_without_glue_table_input_launches_reconcile(enable):
    enable.seed_record(state="deregistered", generation=5, schemaHash=dataCatalogKeys.schema_hash(SCHEMA))
    enable.seed_table("file_index")
    enable.seed_table("imu")
    assert enable.module.reconcile_asset("db1", "a1") == "launched"
    assert [reason for reason, _ in launches(enable)] == ["reconcile"]
    assert not enable.glue.create_table.called and enable.record()["state"] == "enabling"


@pytest.mark.parametrize("bad", [
    {"Name": "a_other_imu", "StorageDescriptor": {"Location": "s3://bkt/assets/a1/.vams-catalog/tables/imu/x/"}},
    {"Name": "NAME", "StorageDescriptor": {"Location": "s3://other-bucket/assets/a1/.vams-catalog/tables/imu/x/"}},
    {"Name": "NAME", "StorageDescriptor": {"Location": "s3://bkt/assets/a2/.vams-catalog/tables/imu/x/"}},
])
def test_a_stored_input_naming_another_table_or_location_is_not_sent_to_glue(enable, bad):
    bad = copy.deepcopy(bad)
    if bad["Name"] == "NAME":
        bad["Name"] = f"a_{enable.asset_key()}_imu"
    enable.seed_record(state="deregistered", generation=5, schemaHash=dataCatalogKeys.schema_hash(SCHEMA))
    enable.seed_table("file_index")
    enable.seed_table("imu", glue_table_input=bad)
    assert enable.module.reconcile_asset("db1", "a1") == "launched"
    assert not enable.glue.create_table.called


def _seed_with_input(enable, table_input, location=".vams-catalog/tables/imu/0123456789ab/", index=None):
    enable.seed_record(state="deregistered", generation=5, schemaHash=dataCatalogKeys.schema_hash(SCHEMA))
    enable.state_table.put_item(Item={**dataCatalogState.catalog_state_key("db1", "a1", "TABLE#file_index"),
                                      "source": "extract",
                                      "location": index or ".vams-catalog/tables/file_index/0123456789ab/"})
    enable.state_table.put_item(Item={**dataCatalogState.catalog_state_key("db1", "a1", "TABLE#imu"),
                                      "source": "extract", "location": location, "glueTableInput": table_input})


def _input(enable, location, **extra):
    return {"Name": f"a_{enable.asset_key()}_imu", "StorageDescriptor": {"Location": location}, **extra}


@pytest.mark.parametrize("location", ["s3://bkt/assets/a1/raw/", "s3://bkt/assets/a1/", "s3://bkt/assets/a1/bag/",
                                      "s3://bkt/assets/a1/.vams-catalog/../raw/", "s3://bkt/assets/a1/catalog"])
def test_a_stored_input_outside_the_catalog_folder_and_the_rows_own_folder_is_not_sent(enable, location):
    """An earlier version sent any Location under the asset folder (a table over the user's raw files)."""
    _seed_with_input(enable, _input(enable, location))
    assert enable.module.reconcile_asset("db1", "a1") == "launched"
    assert not enable.glue.create_table.called


@pytest.mark.parametrize("extra", [{"TargetTable": {"CatalogId": "1"}}, {"ViewOriginalText": "x"}, {"Other": 1}])
def test_a_stored_input_with_a_field_a_commit_does_not_send_is_not_sent(enable, extra):
    _seed_with_input(enable, _input(enable, "s3://bkt/assets/a1/.vams-catalog/tables/imu/0123456789ab/", **extra))
    assert enable.module.reconcile_asset("db1", "a1") == "launched"
    assert not enable.glue.create_table.called


def test_an_in_place_table_at_the_folder_its_row_names_is_registered(enable):
    _seed_with_input(enable, _input(enable, "s3://bkt/assets/a1/bag/", Parameters={"classification": "parquet"}),
                     location="bag/")
    assert enable.module.reconcile_asset("db1", "a1") == "reregistered"
    assert enable.glue.create_table.call_args.kwargs["TableInput"]["StorageDescriptor"]["Location"] == \
        "s3://bkt/assets/a1/bag/"


def test_an_in_place_table_whose_input_names_another_folder_than_its_row_is_not_sent(enable):
    _seed_with_input(enable, _input(enable, "s3://bkt/assets/a1/other/"), location="bag/")
    assert enable.module.reconcile_asset("db1", "a1") == "launched"
    assert not enable.glue.create_table.called


@pytest.mark.parametrize("index", ["raw/", ".vams-catalog/tables/imu/0123456789ab/", ".vams-catalog/tables/file_index/../x/",
                                   "/.vams-catalog/tables/file_index/0123456789ab/", ".vams-catalog/tables/file_index/zz/"])
def test_a_file_index_location_that_is_not_a_run_folder_of_the_index_is_refused(enable, index):
    _seed_with_input(enable, _input(enable, "s3://bkt/assets/a1/.vams-catalog/tables/imu/0123456789ab/"), index=index)
    assert enable.module.reconcile_asset("db1", "a1") == "launched"
    assert not enable.glue.create_table.called and not enable.glue.batch_create_partition.called


def test_a_file_index_row_without_a_location_launches_reconcile(enable):
    enable.seed_record(state="deregistered", generation=5, schemaHash=dataCatalogKeys.schema_hash(SCHEMA))
    enable.state_table.put_item(Item={**dataCatalogState.catalog_state_key("db1", "a1", "TABLE#file_index"),
                                      "source": "extract"})
    assert enable.module.reconcile_asset("db1", "a1") == "launched"
    assert not enable.glue.create_table.called


def test_a_removed_asset_reenabled_clears_the_old_markers(enable):
    seed_catalogued(enable, deregisterCause="capabilityRemoved", failureReason="DataCatalogCommitFailed",
                    pendingWholeAssetRunId="old", pendingWholeAssetReason="reconcile", pendingSince="2026-11-07T09:00:00Z")
    enable.module.reconcile_asset("db1", "a1")
    record = enable.record()
    assert record["state"] == "enabled"
    for attribute in ("deregisterCause", "failureReason"):
        assert attribute not in record
    # the stale pending run is gone and no run is needed: the diff found nothing
    assert "pendingWholeAssetRunId" not in record and launches(enable) == []


# ---------------------------------------------------------------------------------------------------------------
# The delete-marked file_index part
# ---------------------------------------------------------------------------------------------------------------

def test_a_delete_marked_file_index_part_is_restored_by_prune(enable, prune_stub):
    seed_catalogued(enable)
    enable.script.index_part_current = False
    assert enable.module.reconcile_asset("db1", "a1") == "reregistered"
    assert prune_stub.payloads == [{"operation": "restoreFileIndex", "databaseId": "db1", "assetId": "a1",
                                    "generationSeen": None}]
    head = enable.s3.head_object.call_args.kwargs
    assert head["Key"] == ROOT + ".vams-catalog/tables/file_index/0123456789ab/part-all-00000.parquet"
    assert launches(enable) == [] and enable.module.run_coverage_diff.call_count == 1
    assert enable.record()["state"] == "enabled"


def test_a_restore_that_records_a_whole_asset_run_sends_it_and_skips_the_diff(enable, prune_stub):
    seed_catalogued(enable)
    enable.script.index_part_current = False
    prune_stub.outcome = "pendingRecorded"
    original = prune_stub.__call__

    def record_the_run(lambda_client, function_name, payload):    # the prune function records it, as it does live
        enable.state_table.update_item(
            Key=dataCatalogState.catalog_state_key("db1", "a1", dataCatalogState.ASSET_RECORD_KEY),
            UpdateExpression="SET pendingWholeAssetRunId = :r, pendingWholeAssetReason = :why, pendingSince = :s",
            ExpressionAttributeValues={":r": "0a1b2c3d" * 4, ":why": "reconcile", ":s": "2026-01-01T00:00:00Z"})
        return original(lambda_client, function_name, payload)

    enable.module.dataCatalogFileRouting.invoke_prune = record_the_run
    assert enable.module.reconcile_asset("db1", "a1") == "reregistered"
    assert not enable.module.run_coverage_diff.called and [r for r, _ in launches(enable)] == ["reconcile"]
    assert enable.record()["state"] == "enabling"


def test_prune_runs_after_the_lease_is_released(enable, prune_stub):
    seed_catalogued(enable)
    enable.script.index_part_current = False
    seen = []
    original = prune_stub.__call__

    def call(lambda_client, function_name, payload):
        seen.append("commitLeaseOwner" in enable.record())
        return original(lambda_client, function_name, payload)

    enable.module.dataCatalogFileRouting.invoke_prune = call
    enable.module.reconcile_asset("db1", "a1")
    assert seen == [False]


def test_a_prune_that_has_no_version_to_restore_sends_the_pending_run(enable, prune_stub):
    seed_catalogued(enable)
    enable.script.index_part_current = False
    prune_stub.outcome = "pendingRecorded"
    original = prune_stub.__call__

    def call(lambda_client, function_name, payload):
        enable.state_table.update_item(
            Key=dataCatalogState.catalog_state_key("db1", "a1", "ASSET"),
            UpdateExpression="SET pendingWholeAssetRunId = :r, pendingWholeAssetReason = :why, pendingSince = :s",
            ExpressionAttributeValues={":r": "run-from-prune", ":why": "reconcile", ":s": "2026-11-07T10:00:00Z"})
        return original(lambda_client, function_name, payload)

    enable.module.dataCatalogFileRouting.invoke_prune = call
    assert enable.module.reconcile_asset("db1", "a1") == "reregistered"
    assert launches(enable) == [("reconcile", "run-from-prune")]


def test_a_failing_prune_reports_the_record(enable, prune_stub):
    seed_catalogued(enable)
    enable.script.index_part_current = False
    prune_stub.raise_next(dataCatalogFileRouting.PruneInvokeError("assetDataCatalogPrune restoreFileIndex: Unhandled"))
    assert failed_ids(deliver(enable, w.reconcile_body())) == ["m1"]
    assert launches(enable) == []


def test_a_current_file_index_part_calls_no_prune(enable, prune_stub):
    seed_catalogued(enable)
    enable.module.reconcile_asset("db1", "a1")
    assert prune_stub.payloads == []


# ---------------------------------------------------------------------------------------------------------------
# The add-on switched off and on (a new Glue database)
# ---------------------------------------------------------------------------------------------------------------

def test_new_glue_database_reregisters_an_enabled_asset(enable):
    seed_catalogued(enable, state="enabled", catalogInstanceId="2025-01-01T00:00:00Z")
    assert deliver(enable, w.reconcile_body())["batchItemFailures"] == []
    assert enable.glue.create_table.call_count == 1
    record = enable.record()
    assert record["catalogInstanceId"] == "2026-01-01T00:00:00Z" and record["state"] == "enabled"
    assert launches(enable) == [] and enable.module.run_coverage_diff.call_count == 1


def test_the_same_glue_database_changes_nothing(enable):
    seed_catalogued(enable, state="enabled", catalogInstanceId="2026-01-01T00:00:00Z")
    assert enable.module.reconcile_asset("db1", "a1") == "unchanged"
    assert enable.record()["generation"] == 5 and not enable.glue.create_table.called and launches(enable) == []


def test_an_enabled_record_without_an_instance_id_is_registered_once(enable):
    seed_catalogued(enable, state="enabled")
    assert enable.module.reconcile_asset("db1", "a1") == "reregistered"
    assert enable.record()["catalogInstanceId"] == "2026-01-01T00:00:00Z"


def test_m22_type_recompute_on_an_enabled_asset_changes_nothing(enable):
    """A MODIFY whose new image differs only in ``assetType`` leaves at the early exit: no write, Glue or send."""
    seed_catalogued(enable, state="enabled", catalogInstanceId="2026-01-01T00:00:00Z")
    message = json.loads(json.loads(w.stream_body("MODIFY", module=enable.module,
                                                  new_image=w.capability_image(True, assetType={"S": "geo"})))["Message"])
    before = enable.record()
    assert enable.module.process_stream_record(message) == "unchanged"
    assert enable.record() == before and not enable.glue.method_calls and not enable.sqs.send_message.called


def test_readd_during_deregistration_converges(enable, monkeypatch):
    """The capability is added back while a removal is under way; the first write loses its generation."""
    seed_catalogued(enable, state="deregistering", generation=6, deregisterCause="capabilityRemoved")
    stale = dict(enable.record(), state="deregistered", generation=5)
    real = dataCatalogState.get_asset_record
    calls = []

    def read(table, database_id, asset_id):
        calls.append(1)
        return stale if len(calls) == 1 else real(table, database_id, asset_id)

    monkeypatch.setattr(dataCatalogState, "get_asset_record", read)
    assert enable.module.reconcile_asset("db1", "a1") == "reregistered"
    assert enable.record()["generation"] == 8 and enable.record()["state"] == "enabled"
    assert len(calls) >= 2


def test_the_second_pass_of_a_removal_does_not_undo_a_reenable(enable):
    seed_catalogued(enable, state="enabled", catalogInstanceId="2026-01-01T00:00:00Z")
    assert enable.module.reconcile_asset("db1", "a1", 2) == "unchanged"
    assert not enable.glue.method_calls


# ---------------------------------------------------------------------------------------------------------------
# Routing and the audit record
# ---------------------------------------------------------------------------------------------------------------

def test_a_stream_insert_with_the_capability_enables_the_asset(enable):
    enable.script.listing = [page(ROOT + "raw/x.csv")]
    body = w.stream_body("INSERT", module=enable.module, new_image=w.capability_image(True))
    assert failed_ids(deliver(enable, body)) == []
    assert enable.record()["state"] == "enabling" and [r for r, _ in launches(enable)] == ["capabilityEnabled"]


def test_an_unarchived_asset_is_enabled_again(enable):
    seed_catalogued(enable, deregisterCause="archived")
    assert deliver(enable, w.stream_body("INSERT", module=enable.module, new_image=w.capability_image(True))
                   )["batchItemFailures"] == []
    assert enable.glue.create_table.call_count == 1


def test_an_enable_write_is_recorded_as_the_asset_sync_system_action(enable):
    enable.script.listing = [page(ROOT + "raw/x.csv")]
    enable.module.reconcile_asset("db1", "a1")
    calls = enable.module.log_action.call_args_list
    assert len(calls) == 1
    assert calls[0].args[1] == "assetDataCatalogAssetSync" and calls[0].kwargs["details"] == {"operation": "launched"}
    assert calls[0].kwargs["outcome"] == "success"


def test_a_lease_held_pass_that_wrote_nothing_records_no_action(enable):
    seed_catalogued(enable, state="enabling", commitLeaseOwner="commit-1", commitLeaseExpiresAt=w.NOW + 600,
                    catalogInstanceId="2026-01-01T00:00:00Z")
    assert enable.module.reconcile_asset("db1", "a1") == "leaseHeld"
    assert not enable.module.log_action.called


def test_a_failure_after_the_enabling_write_is_recorded_as_a_failed_enable(enable):
    enable.module.run_preflight.side_effect = RuntimeError("down")
    with pytest.raises(RuntimeError):
        enable.module.reconcile_asset("db1", "a1")
    call = enable.module.log_action.call_args
    assert call.kwargs["outcome"] == "failed" and call.kwargs["details"] == {"operation": "enable"}


def test_the_asset_sync_log_names_no_key(enable, caplog):
    enable.module.run_preflight.return_value = PreflightResult(False, "catalogFolderConflict")
    enable.module.reconcile_asset("db1", "a1")
    assert ROOT not in caplog.text

def test_a_new_asset_enabled_empty_has_no_table_rows_and_no_not_registered_marker(enable):
    enable.seed_record(state="deregistered", generation=5)
    enable.script.listing = [page()]
    assert enable.module.reconcile_asset("db1", "a1") == "enabledEmpty"
    assert "tablesNotRegisteredAt" not in enable.record()


@pytest.mark.parametrize("record,registered", [
    (None, False),
    ({"state": "enabled"}, True),
    ({"state": "enabled", "tablesNotRegisteredAt": "2026-12-01T10:00:00Z"}, False),
    ({"state": "enabled", "tablesNotRegisteredAt": "2026-12-01T10:00:00Z",
      "lastCatalogCompletedAt": "2026-12-01T09:00:00Z"}, False),
    ({"state": "enabled", "tablesNotRegisteredAt": "2026-12-01T10:00:00Z",
      "lastCatalogCompletedAt": "2026-12-01T11:00:00Z"}, True),
    ({"state": "enabled", "tablesNotRegisteredAt": "2026-12-01T10:00:00Z",
      "tablesRegisteredAt": "2026-12-01T12:00:00Z"}, True),
])
def test_tables_are_registered_follows_the_marker_and_the_later_commit_or_registration(record, registered):
    assert dataCatalogState.tables_are_registered(record) is registered
