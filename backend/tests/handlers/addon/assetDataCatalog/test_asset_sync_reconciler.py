# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Asset Data Catalog asset reconciler (Task 30a): routing, the desired state, deregistration, the permanent
delete, the second pass and the delayed ``deleteSuperseded`` cleanup (spec 6.1, 6.6, 6.7)."""

import json
from unittest.mock import MagicMock, patch

import pytest

from backend.backend.common.batchItemFailures import failed_records_log_line
from backend.backend.common.eventLogSummary import event_log_summary
from backend.backend.handlers.addon.assetDataCatalog import (  # noqa: F401 - imported at collection, as the shells do
    assetDataCatalogAssetSync, catalogLaunch, dataCatalogFileRouting, dataCatalogKeys, dataCatalogState)
from backend.tests.handlers.addon.assetDataCatalog import assetSyncWorld as w

pytestmark = pytest.mark.unit

STATE = "backend.backend.handlers.addon.assetDataCatalog.dataCatalogState"


def _context(left_ms=900_000):
    return MagicMock(aws_request_id="r1", get_remaining_time_in_millis=MagicMock(return_value=left_ms))


def deliver(world, *bodies):
    event = w.event_of(*bodies)
    return world.module.lambda_handler(event, _context())


def failed_ids(response):
    return [item["itemIdentifier"] for item in response["batchItemFailures"]]


def stream(world, event_name="MODIFY", **kwargs):
    return w.stream_body(event_name, module=world.module, **kwargs)


# ---------------------------------------------------------------------------------------------------------------
# Desired state and routing
# ---------------------------------------------------------------------------------------------------------------

def test_desired_state_table(asset_sync):
    derive = asset_sync.module.derive_desired_state
    assert derive({"assetCapabilities": ["dataCatalogued"]}, None) == ("enabled", None)
    assert derive({"assetCapabilities": ["dataCatalogued"]}, {"x": 1}) == ("enabled", None)
    assert derive({"assetCapabilities": ["other"]}, None) == ("deregistered", "capabilityRemoved")
    # the capability list is absent: read as []
    assert derive({"assetId": "a1"}, None) == ("deregistered", "capabilityRemoved")
    assert derive(None, {"assetCapabilities": ["dataCatalogued"]}) == ("deregistered", "archived")
    assert derive(None, {"assetId": "a1"}) == ("deregistered", "archived")
    assert derive(None, None) == ("gone", None)


def test_asset_keys_strip_the_deleted_suffix(asset_sync):
    seen = []
    with patch.object(asset_sync.module, "reconcile_asset", side_effect=lambda *a, **k: seen.append(a) or "unchanged"):
        response = deliver(asset_sync, stream(asset_sync, "INSERT", db="db1#deleted"))
    assert response == {"batchItemFailures": []}
    assert seen == [("db1", "a1")]


def test_records_from_other_tables_are_ignored(asset_sync):
    tables = [MagicMock(), MagicMock(), MagicMock()]
    with patch.object(asset_sync.module, "asset_table", tables[0]), patch.object(asset_sync.module, "state_table", tables[1]), \
            patch.object(asset_sync.module, "inputs_table", tables[2]):
        response = deliver(asset_sync, stream(asset_sync, "MODIFY", table_name="someOtherTable"))
    assert response == {"batchItemFailures": []}
    assert all(not table.method_calls for table in tables)
    assert asset_sync.no_side_effects()


def test_a_file_reconcile_record_is_ignored(asset_sync):
    assert deliver(asset_sync, w.reconcile_body(reconcile_type="file")) == {"batchItemFailures": []}
    assert asset_sync.no_side_effects()


def test_an_unknown_reconcile_type_is_reported(asset_sync):
    assert failed_ids(deliver(asset_sync, w.reconcile_body(reconcile_type="other"))) == ["m1"]


# ---------------------------------------------------------------------------------------------------------------
# Deregistration
# ---------------------------------------------------------------------------------------------------------------

def _trace(world):
    """Record, at each side effect, the ASSET record's state and whether a lease is held."""
    trace = []

    def snapshot(label):
        record = world.record() or {}
        trace.append((label, record.get("state"), bool(record.get("commitLeaseOwner"))))

    world.glue.batch_delete_partition.side_effect = lambda **k: snapshot("deletePartition") or {"Errors": []}
    world.glue.delete_table.side_effect = lambda **k: snapshot(f"deleteTable:{k['Name']}")
    world.sqs.send_message.side_effect = lambda **k: snapshot("send")
    original = world.lambda_client.invoke.side_effect
    world.lambda_client.invoke.side_effect = lambda **k: snapshot("abort") or original(**k)
    return trace


def test_capability_removed_deregisters_in_order(asset_sync):
    world = asset_sync
    world.seed_standard()
    world.seed_asset(capabilities=[])  # the capability was removed from the live row
    world.seed_execution_input("e1", w.NOW - 100)
    trace = _trace(world)
    assert world.module.reconcile_asset("db1", "a1") == "deregistered"
    record = world.record()
    assert record["state"] == "deregistered" and record["deregisterCause"] == "capabilityRemoved"
    assert record["generation"] == 6  # one increment per conditional state write: deregistering, then deregistered
    assert "catalogedDatabaseId" not in record and "allListPartition" not in record
    assert "commitLeaseOwner" not in record  # the lease is released
    assert world.glue.batch_delete_partition.call_count == 1
    assert world.glue.batch_delete_partition.call_args.kwargs["PartitionsToDelete"] == [
        {"Values": [world.db_key(), world.asset_key()]}]
    assert world.glue.batch_delete_partition.call_args.kwargs["TableName"] == "file_index"
    deleted = [call.kwargs["Name"] for call in world.glue.delete_table.call_args_list]
    assert deleted == [f"a_{world.asset_key()}_telemetry"]  # never file_index
    sends = world.sqs.send_message.call_args_list
    assert len(sends) == 1 and sends[0].kwargs["DelaySeconds"] == 60
    assert json.loads(sends[0].kwargs["MessageBody"])["deregisterPass"] == 2
    assert {item["recordKey"] for item in world.partition()} >= {
        "ASSET", "TABLE#file_index", "TABLE#telemetry", w._mod("dataCatalogKeys").file_record_key("/raw/x.csv", "v1")}
    # the order: abort while deregistering and without the lease, Glue and the send while holding it
    assert trace[0] == ("abort", "deregistering", False)
    assert all(state == "deregistering" and lease for _label, state, lease in trace[1:])
    assert [label for label, *_ in trace] == ["abort", "deletePartition", f"deleteTable:a_{world.asset_key()}_telemetry",
                                              "send"]


def test_archived_asset_deregisters_with_cause_archived(asset_sync):
    asset_sync.seed_standard()
    asset_sync.remove_asset_rows()
    asset_sync.seed_asset(archived=True)
    assert asset_sync.module.reconcile_asset("db1", "a1") == "deregistered"
    assert asset_sync.record()["deregisterCause"] == "archived"


def test_the_commit_lease_held_by_another_owner_reports_the_record_and_keeps_the_progress(asset_sync):
    world = asset_sync
    world.seed_standard(commitLeaseOwner="a-commit", commitLeaseExpiresAt=w.NOW + 500)
    world.seed_asset(capabilities=[])
    response = deliver(world, w.reconcile_body())
    assert failed_ids(response) == ["m1"]
    assert world.record()["state"] == "deregistering"  # a commit's guard now refuses; the redelivery resumes
    assert not world.glue.method_calls
    world.state_table.update_item(Key={"databaseId:assetId": "db1:a1", "recordKey": "ASSET"},
                                  UpdateExpression="REMOVE commitLeaseOwner, commitLeaseExpiresAt")
    assert deliver(world, w.reconcile_body()) == {"batchItemFailures": []}
    assert world.record()["state"] == "deregistered"


def test_m19_capability_removal_is_read_from_the_live_row(asset_sync):
    world = asset_sync
    world.seed_standard()
    world.seed_asset(capabilities=[])
    message = json.loads(json.loads(stream(world, "MODIFY", new_image=w.capability_image(False)))["Message"])
    assert world.module.process_stream_record(message) == "deregistered"  # only NewImage came with the record
    snapshot = world.record()
    world.glue.reset_mock(), world.sqs.reset_mock(), world.lambda_client.reset_mock()
    assert world.module.process_stream_record(message) == "unchanged"
    assert world.record() == snapshot
    assert world.no_side_effects()


def test_m21_auto_created_asset_without_the_capability_writes_nothing(asset_sync):
    world = asset_sync
    world.seed_asset(capabilities=None, createdBy="SYSTEM_USER")  # bucket sync created it, no capability list
    message = json.loads(json.loads(stream(world, "INSERT"))["Message"])
    assert world.module.process_stream_record(message) == "unchanged"
    assert world.partition() == []
    assert world.no_side_effects()


def test_provenance_only_modify_is_unchanged_without_a_glue_read(asset_sync):
    world = asset_sync
    world.seed_standard()
    image = w.capability_image(True, lastChangeAt={"S": "2026-11-07T10:00:00Z"}, lastChangeSource={"S": "upload"})
    message = json.loads(json.loads(stream(world, "MODIFY", new_image=image))["Message"])
    before = world.partition()
    assert world.module.process_stream_record(message) == "unchanged"
    assert world.partition() == before
    assert world.no_side_effects()
    # control: the same record without the capability deregisters
    world.seed_asset(capabilities=[])
    control = json.loads(json.loads(stream(world, "MODIFY", new_image=w.capability_image(False)))["Message"])
    assert world.module.process_stream_record(control) == "deregistered"


# ---------------------------------------------------------------------------------------------------------------
# Aborting the runs
# ---------------------------------------------------------------------------------------------------------------

def test_abort_targets_open_catalog_runs_once_each(asset_sync):
    world = asset_sync
    world.seed_standard(openRuns=[{"executionId": "e1", "startedAt": w.NOW - 50}, {"executionId": "e1"},
                                  {"executionId": "e4"}, {"executionId": "ended", "endedAt": w.NOW - 5}])
    world.seed_asset(capabilities=[])
    world.seed_execution_input("e1", w.NOW - 100)
    world.seed_execution_input("e2", w.NOW - 100, workflow="another-workflow")
    world.seed_execution_input("e3", w.NOW - 43200 - 10)  # older than the look-back
    world.seed_execution_input("e5", w.NOW - 100, workflow_db="db1")  # a workflow of the same id in a database
    world.module.reconcile_asset("db1", "a1")
    assert sorted(world.aborted) == ["e1", "e4"]
    for call in world.lambda_client.invoke.call_args_list:
        assert call.kwargs["InvocationType"] == "RequestResponse"
        assert call.kwargs["FunctionName"] == "test-execution-abort"
        payload = json.loads(call.kwargs["Payload"])
        assert payload == w._mod("catalogLaunch").build_abort_event(payload["pathParameters"]["executionId"])


@pytest.mark.parametrize("status", [200, 404])
def test_abort_200_and_404_are_done(asset_sync, status):
    asset_sync.seed_standard(openRuns=[{"executionId": "e1"}])
    asset_sync.seed_asset(capabilities=[])
    asset_sync.abort_answer = {"statusCode": status, "body": json.dumps({"message": "x"})}
    assert deliver(asset_sync, w.reconcile_body()) == {"batchItemFailures": []}
    assert asset_sync.record()["state"] == "deregistered"


def test_abort_of_a_skipped_run_is_done(asset_sync):
    asset_sync.seed_standard(openRuns=[{"executionId": "e1"}])
    asset_sync.seed_asset(capabilities=[])
    asset_sync.abort_answer = {"statusCode": 400,
                               "body": json.dumps({"message": "This execution was skipped and has nothing to abort."})}
    assert deliver(asset_sync, w.reconcile_body()) == {"batchItemFailures": []}
    assert asset_sync.record()["state"] == "deregistered"


@pytest.mark.parametrize("answer, function_error", [({"statusCode": 429}, None), ({"statusCode": 500}, None),
                                                    ({"statusCode": 503}, None), ({"statusCode": 200}, "Unhandled")])
def test_abort_throttle_or_5xx_reports_the_record(asset_sync, answer, function_error):
    asset_sync.seed_standard(openRuns=[{"executionId": "e1"}])
    asset_sync.seed_asset(capabilities=[])
    asset_sync.abort_answer, asset_sync.abort_function_error = answer, function_error
    assert failed_ids(deliver(asset_sync, w.reconcile_body())) == ["m1"]
    assert not asset_sync.glue.method_calls  # nothing was cleaned before the runs were stopped
    assert asset_sync.record()["state"] == "deregistering"
    assert "commitLeaseOwner" not in asset_sync.record()


# ---------------------------------------------------------------------------------------------------------------
# Glue
# ---------------------------------------------------------------------------------------------------------------

def test_batch_delete_partition_errors_fail_the_record(asset_sync):
    asset_sync.seed_standard()
    asset_sync.seed_asset(capabilities=[])
    asset_sync.glue.batch_delete_partition.return_value = {
        "Errors": [{"ErrorDetail": {"ErrorCode": "InternalServiceException"}}]}
    assert failed_ids(deliver(asset_sync, w.reconcile_body())) == ["m1"]
    assert asset_sync.record()["state"] == "deregistering"
    assert not asset_sync.glue.delete_table.called


def test_missing_glue_entities_count_as_done(asset_sync):
    asset_sync.seed_standard()
    asset_sync.seed_asset(capabilities=[])
    asset_sync.glue.batch_delete_partition.return_value = {
        "Errors": [{"ErrorDetail": {"ErrorCode": "EntityNotFoundException"}}]}
    asset_sync.glue.delete_table.side_effect = w.client_error("EntityNotFoundException", "DeleteTable")
    assert deliver(asset_sync, w.reconcile_body()) == {"batchItemFailures": []}
    assert asset_sync.record()["state"] == "deregistered"
    # a missing file_index table, or a missing database, is done too
    asset_sync.glue.batch_delete_partition.side_effect = w.client_error("EntityNotFoundException", "BatchDeletePartition")
    asset_sync.seed_standard()
    asset_sync.seed_asset(capabilities=[])
    assert deliver(asset_sync, w.reconcile_body()) == {"batchItemFailures": []}


def test_a_table_row_with_an_invalid_name_is_never_sent_to_glue(asset_sync):
    asset_sync.seed_standard()
    asset_sync.seed_asset(capabilities=[])
    asset_sync.seed_table("Bad-Name*")
    asset_sync.module.reconcile_asset("db1", "a1")
    assert [c.kwargs["Name"] for c in asset_sync.glue.delete_table.call_args_list] == [
        f"a_{asset_sync.asset_key()}_telemetry"]


# ---------------------------------------------------------------------------------------------------------------
# Permanent delete and the second pass
# ---------------------------------------------------------------------------------------------------------------

def test_gone_deletes_every_catalog_state_row(asset_sync):
    world = asset_sync
    world.seed_standard()
    world.remove_asset_rows()
    assert world.module.reconcile_asset("db1", "a1") == "gone"
    assert world.partition() == []
    assert [c.kwargs["Name"] for c in world.glue.delete_table.call_args_list] == [f"a_{world.asset_key()}_telemetry"]
    assert json.loads(world.sqs.send_message.call_args.kwargs["MessageBody"])["deregisterPass"] == 2
    # the second pass: no row, the tables are listed by prefix, and a name outside the prefix is never deleted
    world.glue.reset_mock()
    world.sqs.reset_mock()
    prefix = f"a_{world.asset_key()}_"
    world.glue.get_tables.return_value = {"TableList": [{"Name": prefix + "telemetry"}, {"Name": prefix + "extra"},
                                                        {"Name": "a_other_telemetry"}]}
    assert world.module.reconcile_asset("db1", "a1", 2) == "cleaned"
    assert world.glue.get_tables.call_args.kwargs["Expression"] == f"{prefix}.*"
    assert sorted(c.kwargs["Name"] for c in world.glue.delete_table.call_args_list) == [prefix + "extra",
                                                                                         prefix + "telemetry"]
    assert not world.sqs.send_message.called
    assert world.partition() == []


def test_gone_for_an_asset_that_was_never_catalogued_does_nothing(asset_sync):
    assert asset_sync.module.reconcile_asset("db1", "a1") == "unchanged"
    assert asset_sync.no_side_effects()


def test_a_deregistered_desired_state_without_a_record_or_with_a_deregistered_record_is_unchanged(asset_sync):
    asset_sync.seed_asset(capabilities=[])
    assert asset_sync.module.reconcile_asset("db1", "a1") == "unchanged"
    asset_sync.seed_record(state="deregistered", generation=6)
    assert asset_sync.module.reconcile_asset("db1", "a1") == "unchanged"
    assert asset_sync.record()["generation"] == 6 and asset_sync.no_side_effects()


def test_second_pass_removes_stragglers(asset_sync):
    world = asset_sync
    world.seed_standard(state="deregistered", generation=6)
    world.seed_asset(capabilities=[])
    prefix = f"a_{world.asset_key()}_"
    world.glue.get_tables.return_value = {"TableList": [{"Name": prefix + "telemetry"}, {"Name": prefix + "straggler"}]}
    assert world.module.reconcile_asset("db1", "a1", 2) == "cleaned"
    assert sorted(c.kwargs["Name"] for c in world.glue.delete_table.call_args_list) == [prefix + "straggler",
                                                                                         prefix + "telemetry"]
    assert world.record()["state"] == "deregistered" and world.record()["generation"] == 6
    assert "commitLeaseOwner" not in world.record()
    assert not world.sqs.send_message.called


@pytest.mark.parametrize("state", ["enabled", "enabling"])
def test_second_pass_on_a_reenabled_asset_changes_nothing(asset_sync, state):
    asset_sync.seed_standard(state=state)
    asset_sync.seed_asset(capabilities=[])
    before = asset_sync.partition()
    assert asset_sync.module.reconcile_asset("db1", "a1", 2) == "unchanged"
    assert asset_sync.partition() == before
    assert asset_sync.no_side_effects()


def test_second_pass_message_is_read_from_the_reconcile_body(asset_sync):
    asset_sync.seed_standard(state="deregistered", generation=6)
    asset_sync.seed_asset(capabilities=[])
    assert deliver(asset_sync, w.reconcile_body(deregister_pass=2)) == {"batchItemFailures": []}
    assert asset_sync.glue.get_tables.called
    asset_sync.glue.reset_mock()
    assert deliver(asset_sync, w.reconcile_body(deregister_pass=True)) == {"batchItemFailures": []}  # a bool is no pass
    assert not asset_sync.glue.get_tables.called


# ---------------------------------------------------------------------------------------------------------------
# Generation races
# ---------------------------------------------------------------------------------------------------------------

def _racing_reader(world, bump):
    """``get_asset_record`` that, on its first call, returns the record and then lets a rival write move it on."""
    real = world.module.dataCatalogState.get_asset_record
    calls = []

    def read(table, database_id, asset_id):
        record = real(table, database_id, asset_id)
        calls.append(record["generation"] if record else None)
        if len(calls) in bump:
            bump[len(calls)](world)
        return record

    return read, calls


def test_generation_conflict_rederives_and_converges(asset_sync):
    world = asset_sync
    world.seed_standard()
    world.seed_asset(capabilities=[])
    rival = lambda wd: wd.state_table.update_item(  # noqa: E731
        Key={"databaseId:assetId": "db1:a1", "recordKey": "ASSET"}, UpdateExpression="SET generation = :g",
        ExpressionAttributeValues={":g": 5})
    read, calls = _racing_reader(world, {1: rival})
    with patch.object(world.module.dataCatalogState, "get_asset_record", side_effect=read):
        assert world.module.reconcile_asset("db1", "a1") == "deregistered"
    assert calls == [4, 5]  # the second attempt read the new generation
    assert world.record()["generation"] == 7


def test_generation_conflict_where_a_rival_finished_the_work_is_unchanged(asset_sync):
    world = asset_sync
    world.seed_standard()
    world.seed_asset(capabilities=[])
    rival = lambda wd: wd.seed_record(state="deregistered", generation=6)  # noqa: E731
    read, calls = _racing_reader(world, {1: rival})
    with patch.object(world.module.dataCatalogState, "get_asset_record", side_effect=read):
        assert world.module.reconcile_asset("db1", "a1") == "unchanged"
    assert not world.glue.method_calls


def test_max_reconcile_attempts_conflicts_report_the_record(asset_sync):
    world = asset_sync
    world.seed_standard()
    world.seed_asset(capabilities=[])
    counter = {"g": 4}

    def rival(wd):
        counter["g"] += 1
        wd.state_table.update_item(Key={"databaseId:assetId": "db1:a1", "recordKey": "ASSET"},
                                   UpdateExpression="SET generation = :g", ExpressionAttributeValues={":g": counter["g"]})

    read, calls = _racing_reader(world, {n: rival for n in range(1, 10)})
    with patch.object(world.module.dataCatalogState, "get_asset_record", side_effect=read):
        response = deliver(world, w.reconcile_body())
    assert failed_ids(response) == ["m1"]
    assert len(calls) == world.module.MAX_RECONCILE_ATTEMPTS == 3


# ---------------------------------------------------------------------------------------------------------------
# deleteSuperseded
# ---------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("ahead, delay", [(300, 300), (1500, 900), (1, 1)])
def test_delete_superseded_resends_while_not_due(asset_sync, ahead, delay):
    body = w.delete_superseded_body(not_before=w.NOW + ahead)
    assert deliver(asset_sync, body) == {"batchItemFailures": []}
    call = asset_sync.sqs.send_message.call_args
    assert call.kwargs["DelaySeconds"] == delay
    assert call.kwargs["MessageBody"] == body
    assert call.kwargs["QueueUrl"].endswith("test-asset-sync")
    assert not asset_sync.lambda_client.invoke.called


def _accept_prune(world, status=202, function_error=None):
    response = {"StatusCode": status}
    if function_error:
        response["FunctionError"] = function_error
    world.lambda_client.invoke.side_effect = None
    world.lambda_client.invoke.return_value = response


@pytest.mark.parametrize("offset", [0, -5000])
def test_delete_superseded_invokes_prune_asynchronously_when_due(asset_sync, offset):
    _accept_prune(asset_sync)
    assert deliver(asset_sync, w.delete_superseded_body(not_before=w.NOW + offset)) == {"batchItemFailures": []}
    call = asset_sync.lambda_client.invoke.call_args
    assert call.kwargs["FunctionName"] == "assetDataCatalogPrune"
    assert call.kwargs["InvocationType"] == "Event"  # a slow prune cannot hold the batch (round 1 M-2)
    assert json.loads(call.kwargs["Payload"]) == {"operation": "deleteSuperseded", "databaseId": "db1",
                                                  "assetId": "a1"}
    assert not asset_sync.sqs.send_message.called


@pytest.mark.parametrize("status, function_error", [(500, None), (429, None), (202, "Unhandled")])
def test_a_prune_that_is_not_accepted_reports_the_record(asset_sync, status, function_error):
    _accept_prune(asset_sync, status, function_error)
    assert failed_ids(deliver(asset_sync, w.delete_superseded_body())) == ["m1"]


def test_the_invoke_client_has_short_timeouts_for_the_abort_only(asset_sync):
    config = asset_sync.module.invoke_config
    assert config.read_timeout == 120 and config.retries["total_max_attempts"] == 1


def test_a_slow_record_does_not_time_out_the_rest_of_the_batch(asset_sync):
    """Records are not started with under two minutes left; they are reported, not lost, and none fails silently."""
    world = asset_sync
    world.seed_standard()
    world.seed_asset(capabilities=[])
    event = w.event_of(w.reconcile_body(), w.delete_superseded_body(not_before=w.NOW - 1), "not json")
    context = _context()
    context.get_remaining_time_in_millis.side_effect = [800_000, 119_000, 50_000]
    response = world.module.lambda_handler(event, context)
    assert failed_ids(response) == ["m2", "m3"]
    assert world.record()["state"] == "deregistered"  # the first record ran
    assert not world.lambda_client.invoke.call_args_list or all(
        "pathParameters" in json.loads(c.kwargs["Payload"]) for c in world.lambda_client.invoke.call_args_list)


MALFORMED = [
    w.delete_superseded_body(databaseId=w.OMIT), w.delete_superseded_body(assetId=w.OMIT),
    w.delete_superseded_body(db="a#b"), w.delete_superseded_body(asset="a#b"), w.delete_superseded_body(db=7),
    w.delete_superseded_body(asset=""), w.delete_superseded_body(db="x" * 64),
    w.delete_superseded_body(not_before=-1), w.delete_superseded_body(not_before="12"),
    w.delete_superseded_body(not_before=w.NOW * 1000),  # milliseconds for seconds: never re-sent for ever
    w.delete_superseded_body(not_before=w.NOW + 86401),
    w.delete_superseded_body(not_before=1.5), w.delete_superseded_body(not_before=True),
    w.delete_superseded_body(notBefore=w.OMIT), w.delete_superseded_body(kind="somethingElse"),
]


@pytest.mark.parametrize("body", MALFORMED)
def test_malformed_delete_superseded_is_reported_and_skips_the_walker(asset_sync, body):
    with patch.object(asset_sync.module, "walk_with_failures", wraps=asset_sync.module.walk_with_failures) as walker:
        response = deliver(asset_sync, body)
    assert failed_ids(response) == ["m1"]
    assert not walker.called  # the record never reached the walker
    assert not asset_sync.sqs.send_message.called and not asset_sync.lambda_client.invoke.called


def test_an_asset_id_with_spaces_is_a_valid_delete_superseded_id(asset_sync):
    _accept_prune(asset_sync)
    assert deliver(asset_sync, w.delete_superseded_body(asset="my asset.v1")) == {"batchItemFailures": []}
    assert json.loads(asset_sync.lambda_client.invoke.call_args.kwargs["Payload"])["assetId"] == "my asset.v1"


def test_the_parser_names_the_failure(asset_sync):
    with pytest.raises(asset_sync.module.InvalidAssetSyncMessage):
        asset_sync.module.parse_delete_superseded({"kind": "deleteSuperseded", "databaseId": "db1"})
    assert asset_sync.module.parse_delete_superseded(json.loads(w.delete_superseded_body())) == ("db1", "a1", w.NOW)


def test_mixed_batch_routes_each_record(asset_sync):
    _accept_prune(asset_sync)
    asset_sync.seed_standard()
    asset_sync.seed_asset(capabilities=[])
    response = deliver(asset_sync, w.delete_superseded_body(not_before=w.NOW - 1),
                       stream(asset_sync, "MODIFY", new_image=w.capability_image(False)), "this is not json")
    assert failed_ids(response) == ["m3"]
    assert asset_sync.record()["state"] == "deregistered"
    assert asset_sync.lambda_client.invoke.call_args.kwargs["InvocationType"] == "Event"


# ---------------------------------------------------------------------------------------------------------------
# Audit, logging and the stub
# ---------------------------------------------------------------------------------------------------------------

def test_a_write_is_recorded_as_the_asset_sync_system_action(asset_sync):
    world = asset_sync
    world.seed_standard()
    world.seed_asset(capabilities=[])
    world.module.reconcile_asset("db1", "a1")
    assert world.module.log_action.call_count == 1
    call = world.module.log_action.call_args
    assert call.args[1] == "assetDataCatalogAssetSync"
    assert call.kwargs["outcome"] == "success" and call.kwargs["database_id"] == "db1"
    assert call.kwargs["asset_id"] == "a1" and call.kwargs["details"] == {"operation": "deregistered"}
    world.module.log_action.reset_mock()
    world.seed_standard(state="deregistered", generation=6)
    world.seed_asset(capabilities=[])
    world.module.reconcile_asset("db1", "a1")  # control: nothing to do
    assert not world.module.log_action.called


def test_an_unchanged_asset_records_nothing(asset_sync):
    asset_sync.seed_asset(capabilities=None)
    asset_sync.module.reconcile_asset("db1", "a1")
    assert not asset_sync.module.log_action.called


def test_a_failure_after_a_write_is_recorded_as_failed(asset_sync):
    world = asset_sync
    world.seed_standard(openRuns=[{"executionId": "e1"}])
    world.seed_asset(capabilities=[])
    world.abort_answer = {"statusCode": 500}
    with pytest.raises(world.module.AbortFailed):
        world.module.reconcile_asset("db1", "a1")
    assert world.module.log_action.call_args.kwargs["outcome"] == "failed"


def test_logs_carry_ids_and_counts_only(asset_sync):
    world = asset_sync
    world.seed_asset()  # the capability is present and no ASSET record exists: the enable branch
    image = w.capability_image(True, assetName={"S": "SECRET-ASSET-NAME"}, description={"S": "SECRET-DESCRIPTION"})
    body = stream(world, "INSERT", new_image=image)  # the enable branch reports it until Task 30b
    event = w.event_of(body)
    with patch.object(world.module, "logger") as logger:
        response = world.module.lambda_handler(event, _context())
    assert failed_ids(response) == ["m1"]
    logged = [str(arg) for method in ("info", "warning", "error", "debug") for call in getattr(logger, method).call_args_list
              for arg in call.args]
    assert not any("SECRET" in text for text in logged)
    assert logger.info.call_args_list[0].args == (event_log_summary(event),)
    assert logger.warning.call_args.args == (failed_records_log_line([{"itemIdentifier": "m1"}]),)


@pytest.mark.temporary  # pins the stub enable branch Task 30b replaces
def test_enable_branch_reports_failure_until_task_30b(asset_sync):
    asset_sync.seed_asset()  # capability present, no ASSET record
    assert failed_ids(deliver(asset_sync, w.reconcile_body())) == ["m1"]
    assert asset_sync.partition() == [] and asset_sync.no_side_effects()
    with pytest.raises(NotImplementedError):
        asset_sync.module.reconcile_asset("db1", "a1")


# ---------------------------------------------------------------------------------------------------------------
# Round 1 review: the second pass holds the lease (M-1), the abort cap (L-1) and its bounded collection (L-2)
# ---------------------------------------------------------------------------------------------------------------

def test_second_pass_with_a_foreign_lease_reports_the_record_and_cleans_nothing(asset_sync):
    world = asset_sync
    world.seed_standard(state="deregistered", generation=6, commitLeaseOwner="a-commit",
                        commitLeaseExpiresAt=w.NOW + 500)
    world.seed_asset(capabilities=[])
    assert failed_ids(deliver(world, w.reconcile_body(deregister_pass=2))) == ["m1"]
    assert not world.glue.method_calls
    assert world.record()["commitLeaseOwner"] == "a-commit"  # another owner's lease is never released here


def test_second_pass_holds_the_lease_at_every_glue_call_and_releases_it(asset_sync):
    world = asset_sync
    world.seed_standard(state="deregistered", generation=6)
    world.seed_asset(capabilities=[])
    prefix = f"a_{world.asset_key()}_"
    seen = []

    def snapshot(label, result=None):
        seen.append((label, bool((world.record() or {}).get("commitLeaseOwner"))))
        return result

    world.glue.batch_delete_partition.side_effect = lambda **k: snapshot("partition", {"Errors": []})
    world.glue.get_tables.side_effect = lambda **k: snapshot("list", {"TableList": [{"Name": prefix + "x"}]})
    world.glue.delete_table.side_effect = lambda **k: snapshot("table")
    assert world.module.reconcile_asset("db1", "a1", 2) == "cleaned"
    assert seen and all(held for _label, held in seen)
    assert "commitLeaseOwner" not in world.record()


def test_the_abort_cap_is_enforced_and_logged(asset_sync):
    world = asset_sync
    world.seed_standard()
    world.seed_asset(capabilities=[])
    cap = world.module.MAX_ABORTS_PER_PASS
    for index in range(cap + 1):
        world.seed_execution_input(f"e{index:04d}", w.NOW - 100)
    with patch.object(world.module, "logger") as logger:
        world.module.reconcile_asset("db1", "a1")
    assert len(world.aborted) == cap == 500
    assert len(set(world.aborted)) == cap
    assert any("aborting the first 500" in str(c.args[0]) for c in logger.warning.call_args_list)
    assert world.record()["state"] == "deregistered"


def test_the_abort_collection_stops_at_the_cap_and_the_page_bound(asset_sync):
    world = asset_sync
    world.seed_standard(openRuns=[{"executionId": "open1"}])
    pages = []

    class Pager:
        def query(self, **kwargs):
            pages.append(kwargs.get("ExclusiveStartKey"))
            rows = [{"workflowId": "system-asset-data-catalog", "workflowDatabaseId": "GLOBAL",
                     "workflowExecutionId": f"p{len(pages)}-{n}"} for n in range(300)]
            return {"Items": rows, "LastEvaluatedKey": {"k": len(pages)}}

    ids = world.module._catalog_execution_ids(
        world.module.AssetSyncClients(None, None, Pager(), None, None, None), "db1", "a1", world.record())
    assert ids[0] == "open1"  # the open runs come first
    assert len(ids) == 601 and len(pages) == 2  # stopped one id past the cap, not at the end of the index

    class Endless(Pager):
        def query(self, **kwargs):
            pages.append(1)
            return {"Items": [], "LastEvaluatedKey": {"k": 1}}

    pages.clear()
    world.module._catalog_execution_ids(
        world.module.AssetSyncClients(None, None, Endless(), None, None, None), "db1", "a1", None)
    assert len(pages) == world.module.MAX_INPUT_PAGES
