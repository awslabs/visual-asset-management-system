# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Asset Data Catalog reconcile sweep."""

import base64
import io
import json
import re
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from backend.backend.handlers.addon.assetDataCatalog import (  # noqa: F401 - imported at collection, before fixtures
    assetDataCatalogAssetSync, assetDataCatalogReconcileSweep, dataCatalogState)
from backend.backend.handlers.addon.assetDataCatalog.assetDataCatalogReconcileSweep import (
    TERMINAL_STATUSES, decode_start_after, encode_start_after)
from backend.backend.handlers.addon.assetDataCatalog.catalogLaunch import build_execution_details_event
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogCoverageDiff import CoverageResult
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogKeys import asset_key, db_key
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogLaunches import build_launch_message, utc_iso
from backend.backend.models.addon.assetDataCatalog import ReconcileSweepRequestModel
from backend.tests.handlers.addon.assetDataCatalog import dataCatalogSubscriberHarness as h
from backend.tests.handlers.addon.assetDataCatalog.dataCatalogSubscriberHarness import (
    UPLOAD_STAMP, archive_asset_row, asset_record, delete_asset_rows, put_object, seed_data_catalog_asset,
    seed_file_record, seed_registration, set_index_ready)

pytestmark = pytest.mark.unit

NOW = 1794045600
iso = utc_iso
asset_reconcile_body = assetDataCatalogAssetSync.asset_reconcile_body
NOTHING = CoverageResult("ran", 0, False, 0, 0, [], False)
RUN_ID = "0a1b2c3d" * 4

# Per-test state the fixture resets.
glue = None
glue_tables = []
glue_partitions = []
details = {}
_asset_sync_seen = []
_launcher_seen = []
_events = []
_reads = []
run_coverage_diff = None


glue_page_size = 100


def _glue_page(items, kwargs, key):
    start = int(kwargs.get("NextToken") or 0)
    chunk = items[start:start + glue_page_size]
    page = {key: chunk}
    if start + glue_page_size < len(items):
        page["NextToken"] = str(start + glue_page_size)
    return page


def _get_tables(**kwargs):
    tables = [{"Name": name} if isinstance(name, str) else name for name in glue_tables]
    return _glue_page(tables, kwargs, "TableList")


def _get_partitions(**kwargs):
    return _glue_page([{"Values": values} if isinstance(values, list) else values for values in glue_partitions],
                      kwargs, "Partitions")


class _LambdaRecorder:
    def invoke(self, **kwargs):
        if kwargs.get("InvocationType") == "Event":
            _events.append(kwargs)
            return {"StatusCode": 202}
        _reads.append(kwargs)
        event = json.loads(kwargs["Payload"])
        execution_id = event["pathParameters"]["executionId"]
        status_code, value = details.get(execution_id, (200, "RUNNING"))
        message = {"executionStatus": value} if status_code == 200 else value
        body = {"statusCode": status_code, "body": json.dumps({"message": message})}
        return {"StatusCode": 200, "Payload": io.BytesIO(json.dumps(body).encode())}


@pytest.fixture
def sweep_env(data_catalog_env, prune_stub, monkeypatch):
    global glue, glue_tables, glue_partitions, details, run_coverage_diff
    env = data_catalog_env
    module = assetDataCatalogReconcileSweep
    queue = env.sqs.create_queue(QueueName="asset-sync")["QueueUrl"]
    env.asset_sync_queue_url = queue
    monkeypatch.setenv("ASSET_DATA_CATALOG_ASSET_SYNC_QUEUE_URL", queue)
    monkeypatch.setenv("EXECUTION_ABORT_FUNCTION_NAME", "executionService")
    monkeypatch.setenv("EXECUTION_DETAILS_FUNCTION_NAME", "executionDetails")
    glue = MagicMock()
    glue.get_database.return_value = {"Database": {"CreateTime": datetime(2026, 11, 1, tzinfo=timezone.utc)}}
    glue.get_tables.side_effect = _get_tables
    glue.get_partitions.side_effect = _get_partitions
    global glue_page_size
    glue_page_size = 100
    glue.batch_delete_partition.return_value = {"Errors": []}
    glue_tables, glue_partitions, details = [], [], {}
    _asset_sync_seen.clear()
    _launcher_seen.clear()
    _events.clear()
    _reads.clear()
    recorder = _LambdaRecorder()
    for name, value in (("s3_client", env.s3), ("sqs_client", env.sqs), ("asset_table", env.asset_table),
                        ("bucket_table", env.bucket_table), ("state_table", env.state_table),
                        ("glue_client", glue), ("lambda_client", recorder)):
        monkeypatch.setattr(module, name, value)
    run_coverage_diff = MagicMock(return_value=NOTHING)
    monkeypatch.setattr(module, "run_coverage_diff", run_coverage_diff)
    seed_record()
    return env


def invoke(event, remaining_ms=900_000):
    context = SimpleNamespace(function_name="assetDataCatalogReconcileSweep", aws_request_id="r1",
                              get_remaining_time_in_millis=lambda: remaining_ms)
    return assetDataCatalogReconcileSweep.lambda_handler(event, context)


def seed_record(db="db1", asset="a1", **attributes):
    st = dataCatalogState
    item = {**st.catalog_state_key(db, asset, st.ASSET_RECORD_KEY), "databaseId": db, "assetId": asset,
            "state": "enabled", "generation": 4, "schemaHash": "h1", "dbKey": db_key(db),
            "assetKey": asset_key(db, asset), "dateModified": iso(NOW),
            "catalogInstanceId": st.current_catalog_instance_id(glue, "vams_data_catalog"),
            "allListPartition": st.CATALOG_LIST_PARTITION, "catalogedDatabaseId": db}
    item.update(attributes)
    if item["state"] not in (st.STATE_ENABLING, st.STATE_ENABLED):
        item.pop("allListPartition", None)
        item.pop("catalogedDatabaseId", None)
        item[st.DEREGISTERED_LIST_ATTRIBUTE] = st.DEREGISTERED_LIST_PARTITION
    h.ENV.state_table.put_item(Item=item)


def delete_record(db, asset):
    st = dataCatalogState
    h.ENV.state_table.delete_item(Key=st.catalog_state_key(db, asset, st.ASSET_RECORD_KEY))


def _drain(url, seen):
    sqs = h.ENV.sqs
    while True:
        batch = sqs.receive_message(QueueUrl=url, MaxNumberOfMessages=10, WaitTimeSeconds=0,
                                    VisibilityTimeout=60).get("Messages") or []
        if not batch:
            return list(seen)
        for message in batch:
            seen.append(json.loads(message["Body"]))
            sqs.delete_message(QueueUrl=url, ReceiptHandle=message["ReceiptHandle"])


def asset_sync_messages():
    return _drain(h.ENV.asset_sync_queue_url, _asset_sync_seen)


def launcher_messages():
    return _drain(h.ENV.launcher_queue_url, _launcher_seen)


def self_invocations():
    return list(_events)


def details_reads():
    return list(_reads)


def seed_orphan_table():
    glue_tables.append(f"a_{asset_key('dbX', 'orphan')}_t")


def seed_table_superseded(table, superseded_at):
    st = dataCatalogState
    h.ENV.state_table.put_item(Item={
        **st.catalog_state_key("db1", "a1", st.table_record_key(table)), "glueTableName": f"g_{table}",
        "source": "extract", "location": f".vams-catalog/tables/{table}/bbbbbbbbbbbb/",
        "supersededLocations": [{"location": f".vams-catalog/tables/{table}/aaaaaaaaaaaa/",
                                 "supersededAt": superseded_at}]})


def scan_order_keys():
    items = h.ENV.asset_table.scan()["Items"]
    return [{"databaseId": i["databaseId"], "assetId": i["assetId"]} for i in items
            if "dataCatalogued" in (i.get("assetCapabilities") or [])]


def use_real_coverage_diff():
    from backend.backend.handlers.addon.assetDataCatalog import dataCatalogCoverageDiff
    assetDataCatalogReconcileSweep.run_coverage_diff = dataCatalogCoverageDiff.run_coverage_diff


def sweep_clients_s3():
    return assetDataCatalogReconcileSweep.sweep_clients().s3


def sweep_clients_state_table():
    return assetDataCatalogReconcileSweep.sweep_clients().state_table


def sweep_clients_bucket_table():
    return assetDataCatalogReconcileSweep.sweep_clients().bucket_table


def remove_entry_before_first_removal(mocker, execution_id):
    table = sweep_clients_state_table()
    real = table.update_item
    removals, state = [], {"first": True}

    def wrapper(**kwargs):
        expression = kwargs.get("UpdateExpression", "")
        match = re.search(r"REMOVE openRuns\[\d+\]", expression)
        if match:
            if state["first"]:
                state["first"] = False
                record = dataCatalogState.get_asset_record(table, "db1", "a1")
                index = next(i for i, e in enumerate(record["openRuns"]) if e["executionId"] == execution_id)
                real(Key=kwargs["Key"], UpdateExpression=f"REMOVE openRuns[{index}]")
            removals.append(match.group(0))
        return real(**kwargs)

    mocker.patch.object(table, "update_item", side_effect=wrapper)
    return removals


def entry(run_id="r1", run_key="k1", execution_id="e1", age=1801, **more):
    return {"runId": run_id, "runKey": run_key, "executionId": execution_id, "startedAt": NOW - age, **more}


# --------------------------------------------------------------------------------------------------------------
# Operations, scheduling and the synthetic record
# --------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("event", [{"operation": "both"}, {"source": "aws.events", "detail-type": "Scheduled Event"}])
def test_scheduled_event_runs_both(sweep_env, event):
    seed_orphan_table()
    out = invoke(event)
    assert (out["operation"], out["dryRun"], out["continued"]) == ("both", False, False)
    assert glue.delete_table.call_count == 1


def test_enqueue_runs_every_check_except_purge_orphans(sweep_env):
    seed_record(state="deregistering", dateModified=iso(NOW - 901))
    seed_orphan_table()
    invoke({"operation": "enqueue"})
    assert asset_sync_messages() == [asset_reconcile_body("db1", "a1")] and glue.delete_table.call_count == 0
    invoke({"operation": "purgeOrphans"})
    assert asset_sync_messages() == [asset_reconcile_body("db1", "a1")] and glue.delete_table.call_count == 1


def test_capability_without_asset_record_sends_a_synthetic_record(sweep_env):
    delete_record("db1", "a1")
    out = invoke({"operation": "enqueue"})
    assert asset_sync_messages() == [asset_reconcile_body("db1", "a1")]
    assert out["actions"] == [{"action": "syntheticRecord", "databaseId": "db1", "assetId": "a1", "reason": "noRecord"}]


@pytest.mark.parametrize("arrange,reason", [(lambda: delete_asset_rows("db1", "a1"), "assetGone"),
                                            (lambda: archive_asset_row("db1", "a1"), "assetArchived"),
                                            (lambda: seed_data_catalog_asset(capabilities=()), "notOptedIn")])
def test_record_of_a_gone_archived_or_opted_out_asset_sends_a_synthetic_record(sweep_env, arrange, reason):
    arrange()
    out = invoke({"operation": "enqueue"})
    assert asset_sync_messages() == [asset_reconcile_body("db1", "a1")]
    assert [a["reason"] for a in out["actions"] if a["action"] == "syntheticRecord"] == [reason]


def test_catalog_instance_id_mismatch_sends_a_synthetic_record(sweep_env, mocker):
    spy = mocker.spy(assetDataCatalogReconcileSweep.dataCatalogState, "current_catalog_instance_id")
    seed_record(catalogInstanceId="other")
    seed_data_catalog_asset(asset="a2")
    seed_record(asset="a2")
    spy.reset_mock()
    invoke({"operation": "enqueue"})
    assert asset_sync_messages() == [asset_reconcile_body("db1", "a1")] and spy.call_count == 1


def test_a_record_without_an_instance_id_is_sent_once_to_be_stamped(sweep_env):
    seed_record(catalogInstanceId=None)
    h.ENV.state_table.update_item(Key=dataCatalogState.catalog_state_key("db1", "a1", "ASSET"),
                                  UpdateExpression="REMOVE catalogInstanceId")
    invoke({"operation": "enqueue"})
    assert asset_sync_messages() == [asset_reconcile_body("db1", "a1")]


def test_stuck_deregistering_and_enabling_send_a_synthetic_record(sweep_env):
    for asset, state, age in [("a1", "deregistering", 901), ("a2", "deregistering", 899), ("a3", "enabling", 41401),
                              ("a4", "enabling", 41399)]:
        seed_data_catalog_asset(asset=asset, state=None)
        seed_record(asset=asset, state=state, dateModified=iso(NOW - age))
    invoke({"operation": "enqueue"})
    assert sorted(m["assetId"] for m in asset_sync_messages()) == ["a1", "a3"]


# --------------------------------------------------------------------------------------------------------------
# The coverage diff
# --------------------------------------------------------------------------------------------------------------

def test_coverage_due_runs_the_diff(sweep_env):
    seed_record(coverageCheckDue=True)
    invoke({"operation": "enqueue"})
    [call] = run_coverage_diff.call_args_list
    assert call.args[1:] == ("db1", "a1", "a1/") and call.args[0].prune_function_name == "assetDataCatalogPrune"
    assert call.args[0].bucket_table is sweep_clients_bucket_table()
    run_coverage_diff.reset_mock()
    seed_record(state="deregistered", coverageCheckDue=True)
    invoke({"operation": "enqueue"})
    assert run_coverage_diff.call_count == 0


def test_custom_root_gets_the_diff_on_every_pass_only_until_the_location_index_covers_it(sweep_env):
    seed_data_catalog_asset(root_key="data/a1/", indexed=False)
    seed_record()
    set_index_ready(False)
    out = invoke({"operation": "enqueue"})
    invoke({"operation": "enqueue"})
    assert run_coverage_diff.call_args_list
    assert [c.args[1:] for c in run_coverage_diff.call_args_list] == [("db1", "a1", "data/a1/")] * 2
    assert [a["cause"] for a in out["actions"] if a["action"] == "coverageDiff"] == ["nestedRoot"]
    for arrange in (lambda: set_index_ready(True),
                    lambda: (set_index_ready(False), seed_data_catalog_asset(root_key="data/a1/")),
                    lambda: seed_data_catalog_asset(root_key="a1/", indexed=False)):
        run_coverage_diff.reset_mock()
        arrange()
        seed_record()
        invoke({"operation": "enqueue"})
        assert run_coverage_diff.call_count == 0


def test_derived_root_under_a_database_layout_gets_no_per_pass_diff(sweep_env):
    seed_registration("b5", base_prefix="team1/", assetLayout="{databaseId}/{assetId}")
    set_index_ready(False)
    seed_data_catalog_asset(db="dbA", asset="a9", bucket_id="b5", root_key="team1/dbA/a9/", indexed=False)
    seed_record(db="dbA", asset="a9")
    invoke({"operation": "enqueue"})
    assert run_coverage_diff.call_count == 0
    seed_data_catalog_asset(db="dbA", asset="a8", bucket_id="b5", root_key="team1/a8/", indexed=False)
    seed_record(db="dbA", asset="a8")
    invoke({"operation": "enqueue"})
    assert [c.args[1:] for c in run_coverage_diff.call_args_list] == [("dbA", "a8", "team1/a8/")]


@pytest.mark.parametrize("spelling", ["assets", "/assets", "assets/", "/assets/"])
def test_base_prefix_spelling_does_not_make_a_derived_root_custom(sweep_env, spelling):
    seed_registration("b7", base_prefix=spelling)
    set_index_ready(False)
    seed_data_catalog_asset(asset="s1", bucket_id="b7", root_key="assets/s1/", indexed=False)
    seed_record(asset="s1")
    invoke({"operation": "enqueue"})
    assert run_coverage_diff.call_count == 0


@pytest.mark.parametrize("attributes", [{"retired": True}, {"source": "runtime", "status": "disabled"}])
def test_asset_on_a_registration_that_is_not_active_is_skipped(sweep_env, prune_stub, attributes):
    seed_registration("b1", **attributes)
    seed_table_superseded("t", NOW - 661)
    seed_record(coverageCheckDue=True, state="enabling", dateModified=iso(NOW - 41401),
                pendingWholeAssetRunId=RUN_ID, pendingWholeAssetReason="reconcile", pendingSince=iso(NOW - 1260),
                openRuns=[])
    out = invoke({"operation": "enqueue"})
    assert out["actions"] == [{"action": "skipped", "databaseId": "db1", "assetId": "a1",
                               "reason": "bucketNotConnected"}]
    assert run_coverage_diff.call_count == 0 and prune_stub.payloads == []
    assert (asset_sync_messages(), launcher_messages()) == ([], []) and asset_record()["coverageCheckDue"] is True


def test_asset_scan_skips_an_asset_on_a_disconnected_registration(sweep_env):
    seed_registration("b1", retired=True)
    delete_record("db1", "a1")
    out = invoke({"operation": "enqueue"})
    assert out["actions"] == [{"action": "skipped", "databaseId": "db1", "assetId": "a1",
                               "reason": "bucketNotConnected"}] and asset_sync_messages() == []


def test_a_failing_diff_is_logged_and_the_pass_goes_on(sweep_env):
    seed_record(coverageCheckDue=True)
    run_coverage_diff.side_effect = RuntimeError("down")
    seed_data_catalog_asset(asset="n1", state=None)
    out = invoke({"operation": "enqueue"})
    assert asset_sync_messages() == [asset_reconcile_body("db1", "n1")]
    assert [a["action"] for a in out["actions"] if a["action"] == "coverageDiff"] == ["coverageDiff"]


# --------------------------------------------------------------------------------------------------------------
# Pending runs, schema drift, superseded folders
# --------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("run_attr,since_attr,reason", [
    ("pendingWholeAssetRunId", "pendingSince", "reconcile"),
    ("pendingReprocessRunId", "pendingReprocessSince", "reprocess")])
@pytest.mark.parametrize("age,resent", [(1260, True), (1140, False)])
def test_pending_run_is_resent_after_20_minutes_and_not_before(sweep_env, run_attr, since_attr, reason, age, resent):
    extra = {"pendingWholeAssetReason": "reconcile"} if run_attr == "pendingWholeAssetRunId" else {}
    seed_record(**{run_attr: RUN_ID, since_attr: iso(NOW - age)}, openRuns=[], **extra)
    invoke({"operation": "enqueue"})
    expected = [build_launch_message("db1", "a1", "/", "", RUN_ID, reason)]
    assert launcher_messages() == (expected if resent else [])


@pytest.mark.parametrize("run_attr,since_attr", [("pendingWholeAssetRunId", "pendingSince"),
                                                 ("pendingReprocessRunId", "pendingReprocessSince")])
def test_pending_run_listed_in_open_runs_is_not_resent(sweep_env, run_attr, since_attr):
    seed_record(**{run_attr: RUN_ID, since_attr: iso(NOW - 1260)}, pendingWholeAssetReason="reconcile",
                openRuns=[entry(run_id=RUN_ID, age=60)])
    invoke({"operation": "enqueue"})
    assert launcher_messages() == []


def test_a_planned_pending_run_is_not_resent(sweep_env):
    seed_record(pendingWholeAssetRunId=RUN_ID, pendingWholeAssetReason="reconcile", pendingSince=iso(NOW - 1260),
                plannedAt=iso(NOW - 1200), openRuns=[])
    invoke({"operation": "enqueue"})
    assert launcher_messages() == []


def test_schema_drift_sends_schema_change_only_without_a_pending_run(sweep_env, mocker):
    spy = mocker.spy(assetDataCatalogReconcileSweep.dataCatalogState, "send_whole_asset_run")
    put_object("a1/.vams-catalog/schema.json", json.dumps({"schemaVersion": 1, "tables": []}).encode(), UPLOAD_STAMP)
    seed_record(schemaVersionId="older", schemaHash="h1")
    invoke({"operation": "enqueue"})
    assert spy.call_count == 1 and spy.call_args.args[3:] == ("db1", "a1", "schemaChange", iso(NOW))
    spy.reset_mock()
    seed_record(schemaVersionId="older", schemaHash="h1", pendingWholeAssetRunId=RUN_ID, pendingSince=iso(NOW - 60))
    invoke({"operation": "enqueue"})
    assert spy.call_count == 0


def test_schema_head_with_the_committed_version_reads_no_body(sweep_env, mocker):
    v = put_object("a1/.vams-catalog/schema.json", b"{}", UPLOAD_STAMP)
    seed_record(schemaVersionId=v, schemaHash="h1")
    get = mocker.spy(sweep_clients_s3(), "get_object")
    invoke({"operation": "enqueue"})
    assert get.call_count == 0 and launcher_messages() == []


def test_a_missing_schema_file_is_no_drift(sweep_env):
    invoke({"operation": "enqueue"})
    assert launcher_messages() == []


def test_superseded_locations_past_the_grace_invoke_delete_superseded(sweep_env, prune_stub):
    seed_table_superseded("t", NOW - 661)
    invoke({"operation": "enqueue"})
    assert prune_stub.payloads == [{"operation": "deleteSuperseded", "databaseId": "db1", "assetId": "a1"}]
    prune_stub.payloads.clear()
    seed_table_superseded("t", NOW - 659)
    invoke({"operation": "enqueue"})
    assert prune_stub.payloads == []


def seed_dropped(table, superseded_at):
    st = dataCatalogState
    h.ENV.state_table.put_item(Item={
        **st.catalog_state_key("db1", "a1", f"DROPPED#{table}#aaaaaaaaaaaa"), "table": table,
        "location": f".vams-catalog/tables/{table}/aaaaaaaaaaaa/", "supersededAt": superseded_at})


def test_a_dropped_table_s_folder_past_the_grace_invokes_delete_superseded(sweep_env, prune_stub):
    seed_dropped("u", NOW - 659)
    invoke({"operation": "enqueue"})
    assert prune_stub.payloads == []
    seed_dropped("u", NOW - 661)
    invoke({"operation": "enqueue"})
    assert prune_stub.payloads == [{"operation": "deleteSuperseded", "databaseId": "db1", "assetId": "a1"}]


# --------------------------------------------------------------------------------------------------------------
# Open runs and append-pending
# --------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("pending,cleared", [
    ({"pendingWholeAssetRunId": "r1", "pendingWholeAssetReason": "reconcile", "pendingSince": "2026-11-07T09:00:00Z",
      "plannedAt": "2026-11-07T09:01:00Z"}, True),
    ({"pendingReprocessRunId": "r1", "pendingReprocessSince": "2026-11-07T09:00:00Z"}, True),
    ({"pendingWholeAssetRunId": "r2", "pendingWholeAssetReason": "reconcile",
      "pendingSince": "2026-11-07T09:00:00Z"}, False)])
def test_terminal_open_run_deletes_its_folders_and_clears_matching_pending(sweep_env, prune_stub, pending, cleared):
    seed_record(openRuns=[entry()], **pending)
    details["e1"] = (200, "FAILED")
    invoke({"operation": "enqueue"})
    assert prune_stub.payloads == [{"operation": "deleteRunFolder", "databaseId": "db1", "assetId": "a1",
                                    "runKey": "k1"}]
    rec = asset_record()
    assert rec["openRuns"] == [] and all((name not in rec) == cleared for name in pending)


def test_the_sweep_heals_a_failed_runs_stuck_pending_marker_and_keeps_the_failure_code(sweep_env, prune_stub):
    # A failed whole-asset run left its marker. Its openRuns entry carries endedAt, so the sweep removes the entry
    # and the marker together; the generic code stays, so the status route says failed and not building.
    seed_record(state="enabling", failureReason="DataCatalogRunFailed", openRuns=[entry(run_id="r1", endedAt=NOW - 10)],
                pendingWholeAssetRunId="r1", pendingWholeAssetReason="capabilityEnabled",
                pendingSince=iso(NOW - 3000), plannedAt=iso(NOW - 2990))
    invoke({"operation": "enqueue"})
    rec = asset_record()
    assert rec["openRuns"] == [] and rec["failureReason"] == "DataCatalogRunFailed"
    assert not {"pendingWholeAssetRunId", "pendingWholeAssetReason", "pendingSince", "plannedAt"} & set(rec)
    assert launcher_messages() == []


def test_details_404_counts_as_terminal(sweep_env, prune_stub):
    seed_record(openRuns=[entry()])
    details["e1"] = (404, "Execution not found")
    invoke({"operation": "enqueue"})
    assert [p["operation"] for p in prune_stub.payloads] == ["deleteRunFolder"] and asset_record()["openRuns"] == []


def test_route_not_served_404_is_not_terminal(sweep_env, prune_stub):
    seed_record(openRuns=[entry()])
    details["e1"] = (404, "Not Found")
    invoke({"operation": "enqueue"})
    assert prune_stub.payloads == [] and len(asset_record()["openRuns"]) == 1


@pytest.mark.parametrize("status,terminal", [("SUCCEEDED", True), ("FAILED", True), ("ABORTED", True),
                                             ("TIMED_OUT", True), ("SKIPPED", True), ("RUNNING", False),
                                             ("CANCELLED", False)])
def test_terminal_statuses_are_the_execution_outputs_set(sweep_env, status, terminal):
    assert set(TERMINAL_STATUSES) == {"SUCCEEDED", "FAILED", "ABORTED", "TIMED_OUT", "SKIPPED"}
    seed_record(openRuns=[entry()])
    details["e1"] = (200, status)
    invoke({"operation": "enqueue"})
    assert (asset_record()["openRuns"] == []) == terminal


def test_skipped_open_run_is_removed_and_keeps_its_pending_run(sweep_env, prune_stub):
    seed_record(openRuns=[entry(run_id="r1")], pendingWholeAssetRunId="r1", pendingWholeAssetReason="reconcile",
                pendingSince=iso(NOW - 1801))
    details["e1"] = (200, "SKIPPED")
    invoke({"operation": "enqueue"})
    rec = asset_record()
    assert rec["openRuns"] == [] and (rec["pendingWholeAssetRunId"], rec["pendingWholeAssetReason"]) == (
        "r1", "reconcile")
    assert [p["operation"] for p in prune_stub.payloads] == ["deleteRunFolder"]


def test_open_run_younger_than_30_minutes_gets_no_details_read(sweep_env):
    seed_record(openRuns=[entry(age=1799)])
    invoke({"operation": "enqueue"})
    assert details_reads() == [] and len(asset_record()["openRuns"]) == 1
    seed_record(openRuns=[entry(age=1801)])
    details["e1"] = (200, "RUNNING")
    invoke({"operation": "enqueue"})
    assert len(details_reads()) == 1


def test_open_run_older_than_twice_the_timeout_is_terminal_without_a_read(sweep_env, prune_stub):
    assert 2 * assetDataCatalogReconcileSweep.CATALOG_STATE_MACHINE_TIMEOUT_SECONDS == 41400
    seed_record(openRuns=[entry(age=41401)])
    invoke({"operation": "enqueue"})
    assert details_reads() == [] and asset_record()["openRuns"] == []
    assert [p["runKey"] for p in prune_stub.payloads] == ["k1"]


def test_an_open_run_that_recorded_its_end_is_terminal_at_once(sweep_env, prune_stub):
    seed_record(openRuns=[entry(age=30, endedAt=NOW - 10)])
    invoke({"operation": "enqueue"})
    assert details_reads() == [] and asset_record()["openRuns"] == []
    assert [p["operation"] for p in prune_stub.payloads] == ["deleteRunFolder"]


def test_a_failed_folder_delete_leaves_the_entry(sweep_env, prune_stub):
    from backend.backend.handlers.addon.assetDataCatalog.dataCatalogFileRouting import PruneInvokeError
    seed_record(openRuns=[entry(age=41401)])
    prune_stub.raise_next(PruneInvokeError("down"))
    invoke({"operation": "enqueue"})
    assert len(asset_record()["openRuns"]) == 1
    invoke({"operation": "enqueue"})
    assert asset_record()["openRuns"] == []


def test_details_read_uses_the_shared_event_builder(sweep_env):
    seed_record(openRuns=[entry()])
    details["e1"] = (200, "RUNNING")
    invoke({"operation": "enqueue"})
    [read] = details_reads()
    assert (read["FunctionName"], read["InvocationType"]) == ("executionDetails", "RequestResponse")
    assert json.loads(read["Payload"]) == build_execution_details_event("e1")
    assert [r for r in details_reads() + self_invocations() if r["FunctionName"] == "executionService"] == []


def test_open_runs_entry_removed_by_execution_id_when_run_ids_repeat(sweep_env, prune_stub):
    seed_record(openRuns=[entry(run_id="direct", run_key="k1", execution_id="e1", age=1801),
                          entry(run_id="direct", run_key="k2", execution_id="e2", age=60)])
    details["e1"] = (200, "FAILED")
    invoke({"operation": "enqueue"})
    assert asset_record()["openRuns"] == [{"runId": "direct", "runKey": "k2", "executionId": "e2",
                                           "startedAt": NOW - 60}]
    assert [p["runKey"] for p in prune_stub.payloads] == ["k1"]


def test_open_runs_removal_rereads_when_the_list_moves(sweep_env, mocker):
    seed_record(openRuns=[entry(run_id="r0", run_key="k0", execution_id="e0", age=60), entry()])
    details["e1"] = (200, "FAILED")
    removals = remove_entry_before_first_removal(mocker, execution_id="e0")
    invoke({"operation": "enqueue"})
    assert asset_record()["openRuns"] == [] and removals == ["REMOVE openRuns[1]", "REMOVE openRuns[0]"]


def test_open_run_in_append_pending_sets_coverage_due_and_diffs_when_enabled(sweep_env):
    seed_record(openRuns=[entry(run_id="r1", age=41401)], appendPendingRunIds={"r1"})
    invoke({"operation": "enqueue"})
    rec = asset_record()
    assert "appendPendingRunIds" not in rec and rec["coverageCheckDue"] is True and run_coverage_diff.call_count == 1


def test_append_pending_on_a_deregistered_record_runs_no_diff(sweep_env):
    seed_record(state="deregistered", appendPendingRunIds={"r1"}, openRuns=[entry(run_id="r1", age=41401)])
    invoke({"operation": "enqueue"})
    assert asset_record()["coverageCheckDue"] is True and run_coverage_diff.call_count == 0


@pytest.mark.parametrize("lease", [{}, {"commitLeaseOwner": "x", "commitLeaseExpiresAt": NOW - 1}])
def test_append_pending_without_open_run_or_lease_sets_coverage_due(sweep_env, lease):
    seed_record(appendPendingRunIds={"r9"}, openRuns=[], **lease)
    invoke({"operation": "enqueue"})
    rec = asset_record()
    assert "appendPendingRunIds" not in rec and rec["coverageCheckDue"] is True and run_coverage_diff.call_count == 1


def test_append_pending_with_a_live_lease_is_left(sweep_env):
    seed_record(appendPendingRunIds={"r9"}, openRuns=[], commitLeaseOwner="x", commitLeaseExpiresAt=NOW + 100)
    invoke({"operation": "enqueue"})
    rec = asset_record()
    assert rec["appendPendingRunIds"] == {"r9"} and "coverageCheckDue" not in rec


def test_a_quiet_deregistered_record_costs_no_asset_read(sweep_env, mocker):
    seed_record(state="deregistered")
    reads = mocker.spy(assetDataCatalogReconcileSweep.fileAttribution, "read_asset_row")
    invoke({"operation": "enqueue"})
    assert reads.call_count == 0
    seed_record(state="deregistered", openRuns=[entry(age=60)])           # control: a record with work is read
    invoke({"operation": "enqueue"})
    assert reads.call_count == 1


# --------------------------------------------------------------------------------------------------------------
# Orphans
# --------------------------------------------------------------------------------------------------------------

def test_purge_orphans_deletes_unowned_tables_and_partitions(sweep_env):
    k1, k2 = asset_key("db1", "a1"), asset_key("db1", "gone")
    glue_tables.extend([f"a_{k1}_t", f"a_{k2}_t", "file_index"])
    glue_partitions.extend([[db_key("db1"), k1]] + [[db_key("db1"), f"{k2[:-2]}{i:02d}"] for i in range(30)])
    invoke({"operation": "purgeOrphans"})
    assert [c.kwargs["Name"] for c in glue.delete_table.call_args_list] == [f"a_{k2}_t"]
    assert [len(c.kwargs["PartitionsToDelete"]) for c in glue.batch_delete_partition.call_args_list] == [25, 5]


def test_an_orphan_younger_than_an_hour_is_left(sweep_env):
    young = datetime.fromtimestamp(NOW - 600, timezone.utc)
    old = datetime.fromtimestamp(NOW - 7200, timezone.utc)
    glue_tables.extend([{"Name": f"a_{asset_key('d', 'young')}_t", "CreateTime": young},
                        {"Name": f"a_{asset_key('d', 'old')}_t", "CreateTime": old}])
    invoke({"operation": "purgeOrphans"})
    assert [c.kwargs["Name"] for c in glue.delete_table.call_args_list] == [f"a_{asset_key('d', 'old')}_t"]


def test_a_table_that_does_not_follow_the_naming_is_never_deleted(sweep_env):
    glue_tables.extend(["a_short", "a_" + "z" * 32 + "x_t", "user_table"])
    invoke({"operation": "purgeOrphans"})
    assert glue.delete_table.call_count == 0


def test_dry_run_reports_and_changes_nothing(sweep_env, prune_stub):
    seed_record(state="deregistering", dateModified=iso(NOW - 901))
    seed_orphan_table()
    seed_data_catalog_asset(asset="a2")
    seed_record(asset="a2", pendingWholeAssetRunId=RUN_ID, pendingWholeAssetReason="reconcile",
                pendingSince=iso(NOW - 1260))
    out = invoke({"operation": "both", "dryRun": True})
    assert sorted(a["action"] for a in out["actions"]) == ["purgeTable", "resendPendingRun", "syntheticRecord"]
    assert (asset_sync_messages(), launcher_messages(), prune_stub.payloads) == ([], [], [])
    assert glue.delete_table.call_count == 0


def test_table_count_above_160000_logs_a_warning(sweep_env, mocker):
    log = mocker.patch.object(assetDataCatalogReconcileSweep, "logger", MagicMock())
    global glue_page_size
    glue_page_size = 10**6
    glue_tables.extend(f"t{i}" for i in range(160001))
    invoke({"operation": "enqueue"})
    [warning] = [c.args[0] for c in log.warning.call_args_list]
    assert "160001" in warning and "200,000" in warning
    log.reset_mock()
    glue_tables.pop()
    invoke({"operation": "enqueue"})
    assert log.warning.call_count == 0


def test_database_id_limits_the_scope(sweep_env, mocker):
    for db in ("db1", "db2"):
        seed_data_catalog_asset(db=db, asset="n1", state=None)
    queries = mocker.spy(sweep_clients_state_table(), "query")
    invoke({"operation": "enqueue", "databaseId": "db1"})
    assert asset_sync_messages() == [asset_reconcile_body("db1", "n1")]
    assert {c.kwargs["IndexName"] for c in queries.call_args_list if "IndexName" in c.kwargs} == {
        "CatalogedAssetsByDatabaseGSI", "DeregisteredAssetsGSI"}      # never the all-databases index


# --------------------------------------------------------------------------------------------------------------
# Continuation, paging, the request and the audit
# --------------------------------------------------------------------------------------------------------------

def test_continues_itself_when_under_120_seconds_remain(sweep_env):
    out = invoke({"operation": "both"}, remaining_ms=119_999)
    [call] = self_invocations()
    body = json.loads(call["Payload"])
    assert out["continued"] is True and (call["FunctionName"], call["InvocationType"]) == (
        "assetDataCatalogReconcileSweep", "Event")
    assert body == {"operation": "both", "dryRun": False, "backfillDeregistered": False, "invocation": 2,
                    "startAfter": body["startAfter"]}
    assert decode_start_after(body["startAfter"]) == ("assetScan", None) and asset_sync_messages() == []
    assert invoke({"operation": "both"}, remaining_ms=120_000)["continued"] is False


def test_stops_at_the_invocation_cap(sweep_env, mocker):
    log = mocker.patch.object(assetDataCatalogReconcileSweep, "logger", MagicMock())
    assert assetDataCatalogReconcileSweep.MAX_SWEEP_INVOCATIONS == 200
    out = invoke({"operation": "both", "invocation": 200}, remaining_ms=119_999)
    assert out["continued"] is False and self_invocations() == []
    [error] = [c.args[0] for c in log.error.call_args_list]
    assert "200" in error and encode_start_after("assetScan", None) in error
    out = invoke({"operation": "both", "invocation": 199}, remaining_ms=119_999)
    [call] = self_invocations()
    assert out["continued"] is True and json.loads(call["Payload"])["invocation"] == 200


def test_a_diff_with_too_little_time_left_waits_for_the_continuation(sweep_env):
    seed_record(coverageCheckDue=True)
    calls = iter([900_000] * 3 + [200_000] * 50)
    context = SimpleNamespace(function_name="assetDataCatalogReconcileSweep",
                              get_remaining_time_in_millis=lambda: next(calls))
    out = assetDataCatalogReconcileSweep.lambda_handler({"operation": "enqueue"}, context)
    assert run_coverage_diff.call_count == 0 and out["continued"] is True
    assert decode_start_after(json.loads(self_invocations()[0]["Payload"])["startAfter"])[0] == "catalogedAssets"


def test_resumes_from_start_after(sweep_env):
    for asset in ("n1", "n2", "n3"):
        seed_data_catalog_asset(asset=asset, state=None)
    order = [k for k in scan_order_keys() if k["assetId"] != "a1"]
    invoke({"operation": "enqueue", "startAfter": encode_start_after("assetScan", order[0])})
    assert [m["assetId"] for m in asset_sync_messages()] == [k["assetId"] for k in order[1:]]
    invoke({"operation": "enqueue", "startAfter": encode_start_after("catalogedAssets", None)})
    assert len(asset_sync_messages()) == 2


def test_a_small_page_size_still_visits_every_asset(sweep_env):
    for asset in ("n1", "n2", "n3"):
        seed_data_catalog_asset(asset=asset, state=None)
    invoke({"operation": "enqueue", "limit": 1})
    assert sorted(m["assetId"] for m in asset_sync_messages()) == ["n1", "n2", "n3"]


def test_request_model_validates_limit_and_start_after():
    assert ReconcileSweepRequestModel().dict() == {"operation": "both", "databaseId": None, "dryRun": False,
                                                   "limit": None, "startAfter": None, "invocation": 1,
                                                   "backfillDeregistered": False}
    assert ReconcileSweepRequestModel(limit=1000).limit == 1000
    for bad in ({"limit": 0}, {"limit": 1001}, {"startAfter": "not*base64"}, {"operation": "compact"},
                {"invocation": 0}):
        with pytest.raises(ValidationError):
            ReconcileSweepRequestModel(**bad)


def test_start_after_round_trips():
    key = {"databaseId:assetId": "db1:a1", "recordKey": "ASSET", "allListPartition": "assetCatalog",
           "dateModified": "2026-11-07T10:00:00Z"}
    token = encode_start_after("catalogedAssets", key)
    assert re.fullmatch(r"[A-Za-z0-9_-]+", token) and decode_start_after(token) == ("catalogedAssets", key)
    unknown_phase = base64.urlsafe_b64encode(b'{"phase": "x", "lastKey": null}').decode().rstrip("=")
    for bad in ("not*base64", base64.urlsafe_b64encode(b"[]").decode().rstrip("="), unknown_phase):
        with pytest.raises(ValueError):
            decode_start_after(bad)
    with pytest.raises(ValueError):
        encode_start_after("everything", None)


def test_performed_actions_are_audited_as_asset_data_catalog_sweep(sweep_env, prune_stub, mocker):
    audit = mocker.patch.object(assetDataCatalogReconcileSweep, "log_action")
    mocker.patch.object(assetDataCatalogReconcileSweep, "current_audit_context", return_value=MagicMock(event={}))
    delete_record("db1", "a1")
    seed_orphan_table()
    invoke({"operation": "both"})
    assert {c.args[1] for c in audit.call_args_list} == {"assetDataCatalogSweep"}
    assert sorted((c.kwargs["details"]["operation"], c.kwargs.get("entity_type") or "asset")
                  for c in audit.call_args_list) == [("purgeTable", "system"), ("syntheticRecord", "asset")]
    audit.reset_mock()
    delete_record("db1", "a1")
    seed_orphan_table()
    invoke({"operation": "both", "dryRun": True})
    assert audit.call_count == 0


def test_entry_log_is_the_event_summary(sweep_env, mocker):
    summary = mocker.patch.object(assetDataCatalogReconcileSweep, "event_log_summary", return_value="summary-line")
    log = mocker.patch.object(assetDataCatalogReconcileSweep, "logger", MagicMock())
    invoke({"operation": "enqueue"})
    assert summary.call_count == 1 and "summary-line" in str(log.info.call_args_list[0].args[0])


def test_m23_lifecycle_expiration_is_found_by_the_next_coverage_diff(sweep_env, prune_stub):
    use_real_coverage_diff()
    seed_data_catalog_asset(root_key="data/a1/", indexed=False)
    seed_record()
    set_index_ready(False)
    seed_file_record("/x.csv", "v1")
    invoke({"operation": "enqueue"})
    assert prune_stub.payloads == [{"operation": "removeFiles", "databaseId": "db1", "assetId": "a1",
                                    "relativeFileKeys": ["/x.csv"], "tableNames": [], "generationSeen": 4}]


# --------------------------------------------------------------------------------------------------------------
# A dead-lettered launch
# --------------------------------------------------------------------------------------------------------------

def test_a_dead_lettered_launch_is_caught_by_the_next_sweep_pass(sweep_env):
    """A load test left 12 files uncatalogued behind 9 dead-lettered whole-asset launches. Now the launcher releases
    the run's marker and sets coverageCheckDue when it gives a launch up, and the sweep's next pass runs the coverage
    diff, which launches the files the lost run would have catalogued."""
    seed_record(pendingWholeAssetRunId=RUN_ID, pendingWholeAssetReason="capabilityEnabled",
                pendingSince=iso(NOW - 7200), pendingLaunchSentAt=iso(NOW - 7200))
    dataCatalogState.release_dead_lettered_launch(h.ENV.state_table, "db1", "a1", RUN_ID, iso(NOW))
    record = asset_record()
    assert "pendingWholeAssetRunId" not in record and record["coverageCheckDue"] is True
    invoke({"operation": "enqueue"})
    [call] = run_coverage_diff.call_args_list
    assert call.args[1:] == ("db1", "a1", "a1/")


def test_the_sweep_sends_a_lost_next_run_again(sweep_env):
    seed_record(pendingWholeAssetRunId="p" * 32, pendingWholeAssetReason="coalesced", pendingSince=iso(NOW - 7200),
                plannedAt=iso(NOW - 7100), nextWholeAssetRunId=RUN_ID, nextWholeAssetReason="coalesced",
                nextSince=iso(NOW - 7000))                                    # never stamped as sent
    invoke({"operation": "enqueue"})
    assert [(m["runId"], m["relativeFileKey"]) for m in launcher_messages()] == [(RUN_ID, "/")]
    assert asset_record()["nextLaunchSentAt"] == iso(NOW)


def test_the_sweep_leaves_a_next_run_stamped_as_sent(sweep_env):
    seed_record(pendingWholeAssetRunId="p" * 32, pendingWholeAssetReason="coalesced", pendingSince=iso(NOW - 7200),
                plannedAt=iso(NOW - 7100), nextWholeAssetRunId=RUN_ID, nextWholeAssetReason="coalesced",
                nextSince=iso(NOW - 7000), nextLaunchSentAt=iso(NOW - 7000))
    invoke({"operation": "enqueue"})
    assert launcher_messages() == []
