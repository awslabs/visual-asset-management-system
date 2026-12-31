#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The guarded commit (moto S3, DynamoDB and SQS; a fake Glue that records every call): the guard's condition, the
row writes in order, deregistration, superseding, exhaustion and the compensation, Glue errors and the failure
reasons. moto does not evaluate a condition and its write as one step; each test drives one call at a time."""

import json
import uuid
from unittest import mock

import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_commit_run_world import (AUX_KEY, BUCKET, DATA, EXECUTION, IMU, LOGS, ROOT, RUN_KEY, SH,
                                              RunWorld, client_error)
from sysdata_catalog_harness import load_local

pytestmark = pytest.mark.unit

PRUNE = uuid.UUID("00000000-0000-4000-8000-000000000000")


class _Crash(BaseException):
    pass


@pytest.fixture()
def make(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        yield RunWorld


def glue_name(world, table):
    return load_local("glueRegistration").glue_table_name(world.asset_key, table)


def test_a_first_commit_registers_the_table_and_the_partition(make):
    world = make()
    world.item("/imu/a.csv")
    result = world.commit()
    assert result["commit"]["outcome"] == "committed" and "outcome" not in result
    assert result["commit"]["generationBefore"] == 7 and result["commit"]["generationAfter"] == 8
    created = world.glue.named("create_table")
    assert [c["TableInput"]["Name"] for c in created] == [glue_name(world, "imu")]
    assert "Description" not in json.dumps(created[0]) and "Comment" not in json.dumps(created[0])
    location = created[0]["TableInput"]["StorageDescriptor"]["Location"]
    assert location == f"s3://{BUCKET}/{ROOT}.vams-catalog/tables/imu/{RUN_KEY}/"
    partition = world.glue.partitions[(world.db_key, world.asset_key)]
    assert partition["StorageDescriptor"]["Location"].endswith(f".vams-catalog/tables/file_index/{RUN_KEY}/")
    assert result["commit"]["tables"] == [{"table": "imu", "source": "extract", "action": "updated", "rows": 2,
                                           "reason": None}]
    row = world.row("TABLE#imu")
    assert row["location"] == f".vams-catalog/tables/imu/{RUN_KEY}/" and row["partCount"] == 1
    assert row["columnsHash"] == load_local("catalogPlan").columns_hash(IMU)
    assert row["glueTableInput"] == created[0]["TableInput"]
    assert world.row("TABLE#file_index")["location"].endswith(f"file_index/{RUN_KEY}/")


def test_commit_condition_and_updates(make):
    world = make()
    world.item("/imu/a.csv")
    world.asset_record(appendPendingRunIds={"direct"}, failureReason="DataCatalogCommitFailed", pendingWholeAssetRunId="x")
    seen = {}
    original = world.states.update_item

    def spy(**kwargs):
        if "ConditionExpression" in kwargs and "openRuns" in kwargs["ConditionExpression"]:
            seen.update(kwargs)
            seen["pending"] = world.record().get("appendPendingRunIds")
        return original(**kwargs)
    world.module.state_table = mock.MagicMock(wraps=world.states)
    world.module.state_table.update_item.side_effect = spy
    world.commit()
    assert seen["ConditionExpression"] == ("#state IN (:enabling, :enabled) AND #generation = :gen AND "
                                           "openRuns[1].executionId = :c0")
    assert seen["ExpressionAttributeValues"][":c0"] == EXECUTION and ":gen" in seen["ExpressionAttributeValues"]
    assert "openRuns[1]" in seen["UpdateExpression"].split("REMOVE")[1]
    assert "direct" in seen["pending"]  # the run id stays in appendPendingRunIds until the rows are written
    record = world.record()
    assert record["state"] == "enabled" and record["generation"] == 8
    assert record["lastCatalogExecutionId"] == EXECUTION and record["schemaHash"] == SH
    assert record["schemaSource"] == "inferred" and record["schemaVersionId"] == "sv1"
    assert "failureReason" not in record and [r["executionId"] for r in record["openRuns"]] == ["exec-1"]
    assert not record.get("appendPendingRunIds")


@pytest.mark.parametrize("attributes, cleared, kept", [
    ({"pendingWholeAssetRunId": "direct", "pendingWholeAssetReason": "reconcile", "pendingSince": "t",
      "plannedAt": "t"}, ["pendingWholeAssetRunId", "pendingWholeAssetReason", "pendingSince", "plannedAt"], []),
    ({"pendingReprocessRunId": "direct", "pendingReprocessSince": "2026-11-07T10:00:00Z"},
     ["pendingReprocessRunId", "pendingReprocessSince"], []),
    ({"pendingReprocessRunId": "other-run", "pendingReprocessSince": "2026-11-07T10:00:00Z"}, [],
     ["pendingReprocessRunId", "pendingReprocessSince"])])
def test_pending_attributes_cleared_only_for_this_run(make, attributes, cleared, kept):
    world = make()
    world.item("/imu/a.csv")
    world.asset_record(**attributes)
    world.commit()
    record = world.record()
    assert all(name not in record for name in cleared)
    assert all(record[name] == attributes[name] for name in kept)


def test_skipped_claimed_sets_coverage_check_due(make):
    world = make()
    world.item("/imu/a.csv")
    world.item("/imu/b.csv", table=None, status="skipped", reason="skippedClaimed")
    world.item("/imu/c.csv", table=None, status="skipped", reason="skippedClaimed")
    result = world.commit()
    assert result["commit"]["counts"]["skippedClaimed"] == 2
    assert world.record()["coverageCheckDue"] is True


def test_coverage_check_due_is_not_cleared_by_a_commit(make):
    world = make()
    world.item("/imu/a.csv")
    world.asset_record(coverageCheckDue=True)
    world.commit()
    assert world.record()["coverageCheckDue"] is True


def test_no_claimed_files_leaves_coverage_check_due_unset(make):
    world = make()
    world.item("/imu/a.csv")
    world.commit()
    assert "coverageCheckDue" not in world.record()


def test_rows_after_the_commit(make):
    world = make()
    relative = world.committed_table("imu", keys=("/old.csv", "/imu/a.csv"))
    world.committed_file_index()
    world.states.put_item(Item={"databaseId:assetId": "db1:a1", "recordKey": world.keys.file_record_key("/imu/a.csv", "v0"),
                                "relativeFileKey": "/imu/a.csv", "versionId": "v0", "state": "current",
                                "schemaHash": SH, "tableNames": ["imu"]})
    world.states.put_item(Item={"databaseId:assetId": "db1:a1", "recordKey": "CLAIM#x#y#z", "executionId": EXECUTION,
                                "expiresAt": 99999999999})
    world.item("/imu/a.csv")
    result = world.commit()
    assert result["commit"]["outcome"] == "committed"
    rows = {r["recordKey"]: r for r in world.rows("FILE#")}
    current = [r for r in rows.values() if r["relativeFileKey"] == "/imu/a.csv"]
    assert len(current) == 1 and current[0]["state"] == "current" and current[0]["versionId"] != "v0"
    assert world.keys.file_record_key("/imu/a.csv", "v0") not in rows
    table = world.row("TABLE#imu")
    assert table["location"] == f".vams-catalog/tables/imu/{RUN_KEY}/"
    assert [s["location"] for s in table["supersededLocations"]] == [relative]
    superseded_at = table["supersededLocations"][0]["supersededAt"]
    assert int(superseded_at) == superseded_at  # integer epoch seconds (DynamoDB returns a Decimal)
    assert table["glueTableInput"]["StorageDescriptor"]["Location"].endswith(f"imu/{RUN_KEY}/")
    assert world.row("CLAIM#x#y#z") is None
    assert not world.record().get("appendPendingRunIds")
    assert world.record().get("commitLeaseOwner") is None
    sent = world.sqs.named("send_message")
    assert len(sent) == 1 and json.loads(sent[0]["MessageBody"])["kind"] == "deleteSuperseded"
    assert json.loads(sent[0]["MessageBody"])["notBefore"] >= 660
    assert sent[0]["DelaySeconds"] <= 900


def test_not_exclusive_in_place_table_is_deregistered(make):
    world = make(tables=(IMU, DATA))
    world.committed_table("data", keys=(), source="inPlace", decl=DATA)
    world.item("/imu/a.csv")
    world.glue.fail.clear()
    result = world.commit(world.state(schema={"tablesToDeregister": [{"table": "data",
                                                                      "reason": "inPlaceLocationNotExclusive"}]}))
    deleted = world.glue.named("delete_table")
    assert [d["Name"] for d in deleted] == [glue_name(world, "data")]
    assert world.row("TABLE#data") is None and world.row("TABLE#imu") is not None
    entry = [t for t in result["commit"]["tables"] if t["table"] == "data"][0]
    assert entry == {"table": "data", "source": "inPlace", "action": "deregistered", "rows": 0,
                     "reason": "inPlaceLocationNotExclusive"}
    assert world.record()["failureReason"] == "DataCatalogTableRegistrationFailed"
    assert result["commit"]["outcome"] == "committed" and "outcome" not in result
    names = [name for name, _ in world.glue.calls]
    assert names.index("delete_table") > names.index("batch_create_partition")


def test_additive_column_change_updates_the_table_in_place(make):
    world = make()
    relative = world.committed_table("imu", keys=("/old.csv",))
    world.committed_file_index()
    wider = dict(IMU, columns=IMU["columns"] + [{"name": "x", "type": "double", "nullable": True}])
    world.tables = [wider]
    before = list(world.glue.calls)
    world.commit(world.state(schema={"columnChanges": {"imu": "additive"}}))
    assert world.s3.named("copy_object") == []
    assert not [c for c in world.s3.named("put_object") if "/.vams-catalog/tables/imu/" in c["Key"]]
    updates = world.glue.named("update_table")
    imu_updates = [u for u in updates if u["TableInput"]["Name"] == glue_name(world, "imu")]
    assert len(imu_updates) == 1
    descriptor = imu_updates[0]["TableInput"]["StorageDescriptor"]
    assert descriptor["Location"].endswith(relative) and "x" in [c["Name"] for c in descriptor["Columns"]]
    assert world.latest(f"{ROOT}.vams-catalog/tables/imu/{RUN_KEY}/") == []
    row = world.row("TABLE#imu")
    assert row["location"] == relative and not row.get("supersededLocations")
    assert row["columnsHash"] == load_local("catalogPlan").columns_hash(wider)
    assert before == []


def test_additive_control_an_unchanged_appended_table_gets_no_update(make):
    world = make()
    world.committed_table("imu", keys=("/o1.csv", "/o2.csv", "/o3.csv"))
    world.committed_file_index()
    world.item("/imu/new.csv")
    world.commit()
    assert world.glue.named("update_table") == [] and world.glue.named("create_table") == []
    assert world.row("TABLE#imu")["partCount"] == 4 and world.row("TABLE#imu")["location"].count(RUN_KEY) == 0


def test_deregistered_during_commit_is_superseded(make):
    world = make()
    world.item("/imu/a.csv")
    original = world.states.update_item

    def deregister_before_guard(**kwargs):
        if "openRuns" in kwargs.get("ConditionExpression", ""):
            original(Key={"databaseId:assetId": "db1:a1", "recordKey": "ASSET"},
                     UpdateExpression="SET #s = :s", ExpressionAttributeNames={"#s": "state"},
                     ExpressionAttributeValues={":s": "deregistering"})
        return original(**kwargs)
    world.module.state_table = mock.MagicMock(wraps=world.states)
    world.module.state_table.update_item.side_effect = deregister_before_guard
    result = world.commit()
    assert result["commit"]["outcome"] == "superseded" and "generationAfter" not in result["commit"]
    assert "outcome" not in result
    assert world.glue.named("delete_table") and world.glue.named("batch_delete_partition")
    assert world.glue.tables == {} and world.glue.partitions == {}


def test_newer_generation_retries(make):
    world = make()
    world.item("/imu/a.csv")
    original = world.states.update_item
    state = {"first": True}

    def bump_once(**kwargs):
        if "openRuns" in kwargs.get("ConditionExpression", "") and state["first"]:
            state["first"] = False
            original(Key={"databaseId:assetId": "db1:a1", "recordKey": "ASSET"}, UpdateExpression="SET generation = :g",
                     ExpressionAttributeValues={":g": 8})
        return original(**kwargs)
    world.module.state_table = mock.MagicMock(wraps=world.states)
    world.module.state_table.update_item.side_effect = bump_once
    prepared = []
    real = world.module.catalogCommit.prepare_commit
    world.module.catalogCommit.prepare_commit = lambda *a, **k: (prepared.append(k.get("repeat")), real(*a, **k))[1]
    result = world.commit()
    assert prepared == [False, True]
    assert result["commit"]["outcome"] == "committed" and result["commit"]["generationAfter"] == 9


def exhaust(world):
    original = world.states.update_item

    def always_bump(**kwargs):
        if "openRuns" in kwargs.get("ConditionExpression", ""):
            record = world.record()
            original(Key={"databaseId:assetId": "db1:a1", "recordKey": "ASSET"}, UpdateExpression="SET generation = :g",
                     ExpressionAttributeValues={":g": int(record["generation"]) + 1})
        return original(**kwargs)
    world.module.state_table = mock.MagicMock(wraps=world.states)
    world.module.state_table.update_item.side_effect = always_bump


def test_exhaustion_restores_and_fails(make):
    world = make()
    old = world.committed_table("imu", keys=("/o1.csv", "/o2.csv", "/o3.csv"))
    world.committed_file_index()
    world.item("/imu/new.csv")
    exhaust(world)
    with mock.patch("uuid.uuid4", return_value=PRUNE):
        result = world.commit()
    assert result["outcome"]["error"] == "DataCatalogCommitConflict"
    locations = world.glue.locations()
    prune_key = load_local("dataCatalogKeys").run_key(f"prune-{PRUNE}")
    assert prune_key == "cf788bdba757"
    row = world.row("TABLE#imu")
    assert row["location"] == f".vams-catalog/tables/imu/{prune_key}/"
    assert [s["location"] for s in row["supersededLocations"]] == [old]
    assert locations[glue_name(world, "imu")].endswith(f"imu/{prune_key}/")
    kept = world.latest(f"{ROOT}{row['location']}")
    sources = {k.rsplit("/", 1)[-1].split("-")[1] for k in kept}
    assert sources == {world.keys.source_key(k) for k in ("/o1.csv", "/o2.csv", "/o3.csv")}
    assert world.record()["coverageCheckDue"] is True
    assert not world.record().get("appendPendingRunIds") and world.record().get("commitLeaseOwner") is None
    assert world.sqs.named("send_message")
    assert [partition for key, partition in locations.items() if key.startswith("partition:")][0].endswith(
        "file_index/aaaaaaaaaaaa/")


def test_stale_version_id_is_a_failed_guard(make):
    world = make()
    world.committed_table("imu", keys=("/o1.csv",))
    world.committed_file_index()
    world.item("/imu/a.csv", parts=2)  # two new parts against one: a rebuild, so UpdateTable runs
    world.glue.fail["update_table"] = [client_error("ConcurrentModificationException"), None]
    result = world.commit()
    assert result["commit"]["outcome"] == "committed"
    assert len(world.glue.named("get_table")) >= 2


def test_a_stale_version_id_on_every_attempt_ends_in_conflict(make):
    world = make()
    world.committed_table("imu", keys=("/o1.csv",))
    world.committed_file_index()
    world.item("/imu/a.csv", parts=2)
    world.glue.fail["update_table"] = [client_error("ConcurrentModificationException")] * 3
    assert world.commit()["outcome"]["error"] == "DataCatalogCommitConflict"


@pytest.mark.parametrize("entries, expected", [
    ([("logs", "failed", "glueTableQuotaExceeded"), ("imu", "updated", None)], "DataCatalogTableRegistrationFailed"),
    ([("data", "deregistered", "inPlaceLocationNotExclusive"), ("imu", "updated", None)],
     "DataCatalogTableRegistrationFailed"),
    ([("logs", "failed", "glueTableQuotaExceeded"), ("imu", "deregistered", "schemaIncompatible")],
     "DataCatalogTableRegistrationFailed"),
    ([("imu", "deregistered", "schemaIncompatible"), ("data", "deregistered", "schemaIncompatible")],
     "DataCatalogSchemaIncompatible"),
    ([("imu", "updated", None), ("logs", "updated", None)], None)])
def test_registration_failure_reason_mapping(entries, expected):
    module = load_local("guardedCommit")
    constants = load_local("catalogConstants")
    result = module.registration_failure_reason([{"table": t, "action": a, "reason": r} for t, a, r in entries])
    assert result == expected
    assert result is None or result in constants.CATALOG_ERROR_CODES


def test_quota_marks_the_table_failed(make):
    world = make(tables=(IMU, LOGS))
    world.item("/imu/a.csv")
    world.item("/logs/l.csv", table="logs")
    world.glue.fail["create_table"] = [client_error("ResourceNumberLimitExceededException"), None]
    result = world.commit()
    by_name = {t["table"]: t for t in result["commit"]["tables"]}
    failed = [t for t in by_name.values() if t["action"] == "failed"]
    assert len(failed) == 1 and failed[0]["reason"] == "glueTableQuotaExceeded" and failed[0]["rows"] == 0
    assert world.row(f"TABLE#{failed[0]['table']}") is None
    assert world.row("TABLE#imu" if failed[0]["table"] == "logs" else "TABLE#logs") is not None
    assert world.record()["failureReason"] == "DataCatalogTableRegistrationFailed"
    assert result["commit"]["outcome"] == "committed" and "outcome" not in result
    # The failed table's run folder holds parts that were never registered: the write list omits them.
    writes = world.aux_json(AUX_KEY + "catalog-commit/writes.json")
    assert not any(f"/{failed[0]['table']}/" in w["key"] for w in writes)


def test_every_table_incompatible_records_schema_incompatible(make):
    world = make(tables=(DATA,))
    world.item("/data/a.csv", table=None, status="failed", reason="schemaIncompatible", mode="inPlaceCheck")
    world.plan[-1]["tableNames"] = ["data"]
    result = world.commit()
    assert result["commit"]["tables"] == [{"table": "data", "source": "inPlace", "action": "deregistered",
                                           "rows": 0, "reason": "schemaIncompatible"}]
    assert world.record()["failureReason"] == "DataCatalogSchemaIncompatible"
    assert result["outcome"] == {"status": "failed", "error": "DataCatalogSchemaIncompatible",
                                 "cause": "The asset's data does not match its catalog schema."}


def test_access_denied_records_glue_catalog_access_denied(make):
    world = make()
    world.item("/imu/a.csv")
    world.glue.fail["create_table"] = [client_error("AccessDeniedException")]
    result = world.commit()
    assert result["outcome"]["error"] == "DataCatalogGlueCatalogAccessDenied"
    assert result["outcome"]["cause"] == ("Data Catalog cannot use this account's AWS Glue Data Catalog. "
                                          "Contact your administrator.")
    assert world.record()["generation"] == 7 and world.rows("TABLE#") == []
    assert world.record().get("commitLeaseOwner") is None


def swap_errors(world):
    def errors(**kwargs):
        world.glue.calls.append(("batch_update_partition", kwargs))
        return {"Errors": [{"PartitionValueList": [], "ErrorDetail": {"ErrorCode": "InternalServiceException"}}]}
    world.glue.batch_update_partition = errors


def test_file_index_swap_error_after_an_append_compensates(make):
    world = make()
    world.committed_table("imu", keys=("/o1.csv", "/o2.csv", "/o3.csv"))
    world.committed_file_index()
    world.item("/imu/a.csv")  # one new part against three: an append
    swap_errors(world)
    with mock.patch("uuid.uuid4", return_value=PRUNE):
        result = world.commit()
    assert result["outcome"]["error"] == "DataCatalogCommitFailed"
    assert world.row("TABLE#imu")["location"] == ".vams-catalog/tables/imu/cf788bdba757/"
    assert world.glue.locations()[glue_name(world, "imu")].endswith(".vams-catalog/tables/imu/cf788bdba757/")
    assert not world.record().get("appendPendingRunIds")
    assert world.record().get("commitLeaseOwner") is None
    for location in world.glue.locations().values():
        assert world.latest(location[len(f"s3://{BUCKET}/"):])


def test_file_index_swap_error_in_a_rebuild_leaves_readable_locations(make):
    world = make()
    world.committed_table("imu", keys=("/o1.csv",))
    world.committed_file_index()
    world.item("/imu/a.csv", parts=2)  # a rebuild
    swap_errors(world)
    result = world.commit()
    assert result["outcome"]["error"] == "DataCatalogCommitFailed"
    for location in world.glue.locations().values():
        assert world.latest(location[len(f"s3://{BUCKET}/"):]), location
    assert world.glue.locations()[glue_name(world, "imu")].endswith("imu/aaaaaaaaaaaa/")


def test_failing_compensation_leaves_the_run_pending(make):
    world = make()
    world.committed_table("imu", keys=("/o1.csv", "/o2.csv", "/o3.csv"))
    world.committed_file_index()
    world.item("/imu/a.csv")  # an append

    def errors(**kwargs):
        world.glue.calls.append(("batch_update_partition", kwargs))
        return {"Errors": [{"PartitionValueList": [], "ErrorDetail": {"ErrorCode": "InternalServiceException"}}]}
    world.glue.batch_update_partition = errors

    class Breaker:
        """The compensation's rebuild copies into the prune folder fail; every other call passes."""

        def __getattr__(self, name):
            target = getattr(world.s3, name)
            if name != "copy_object":
                return target

            def copy(**kwargs):
                if "cf788bdba757" in kwargs["Key"]:
                    raise client_error("InternalError")
                return target(**kwargs)
            return copy
    world.module.s3 = Breaker()
    with mock.patch("uuid.uuid4", return_value=PRUNE):
        result = world.commit()
    assert result["outcome"]["error"] == "DataCatalogCommitFailed"
    assert "direct" in (world.record().get("appendPendingRunIds") or set())
    assert world.record().get("commitLeaseOwner") is None


def test_crash_after_the_swaps_leaves_the_run_for_the_sweep(make):
    world = make()
    world.committed_table("imu", keys=("/o1.csv", "/o2.csv", "/o3.csv"))
    world.committed_file_index()
    world.item("/imu/a.csv", parts=1)
    guard = load_local("guardedCommit")

    def crash(*args, **kwargs):
        raise _Crash()
    world.module.guardedCommit.commit_asset_record = crash
    with pytest.raises(_Crash):
        world.commit()
    record = world.record()
    assert "direct" in record["appendPendingRunIds"] and record["generation"] == 7
    assert [r["executionId"] for r in record["openRuns"]] == ["exec-1", EXECUTION]
    assert world.sqs.named("send_message") == []
    assert guard is not None
    for location in world.glue.locations().values():
        assert world.latest(location[len(f"s3://{BUCKET}/"):])


def test_already_applied_commit_counts_as_success(make):
    world = make()
    world.item("/imu/a.csv")
    first = world.commit()
    assert first["commit"]["generationAfter"] == 8
    calls = len(world.glue.calls)
    world.sqs.calls.clear()
    world.states.delete_item(Key={"databaseId:assetId": "db1:a1", "recordKey": "TABLE#imu"})
    # A retry of the same execution: the guard is applied, so the row writes and the message repeat and nothing
    # before them does (no Glue call, no second increment).
    again = world.commit(world.state(), retry=1)
    assert again["commit"]["outcome"] == "committed" and again["commit"]["generationAfter"] == 8
    assert world.record()["generation"] == 8 and len(world.glue.calls) == calls
    assert len(world.sqs.named("send_message")) == 1
    assert world.row("TABLE#imu") is not None and world.rows("FILE#")


def test_no_change_keeps_the_generation(make):
    world = make()
    world.committed_table("imu", keys=("/o1.csv",))
    world.committed_file_index()
    world.asset_record(schemaHash=SH, schemaVersionId="sv1")
    result = world.commit()
    # Glue is read (the tables are checked to be there, a lost table) and written to only when one is missing.
    assert result["commit"]["outcome"] == "noChange" and {c for c, _ in world.glue.calls} == {"get_table"}
    assert world.record()["generation"] == 7
    assert [r["executionId"] for r in world.record()["openRuns"]] == ["exec-1"]


def test_a_no_change_commit_clears_the_generic_run_failure_code(make):
    # A run that raised an unhandled error records DataCatalogRunFailed and commits nothing; the next run that
    # finds nothing to change is a success and returns the asset to ready. Any other code stays.
    world = make()
    world.committed_table("imu", keys=("/o1.csv",))
    world.committed_file_index()
    world.asset_record(schemaHash=SH, schemaVersionId="sv1", failureReason="DataCatalogRunFailed")
    assert world.commit()["commit"]["outcome"] == "noChange"
    assert "failureReason" not in world.record()


def test_a_no_change_commit_keeps_any_other_failure_code(make):
    world = make()
    world.committed_table("imu", keys=("/o1.csv",))
    world.committed_file_index()
    world.asset_record(schemaHash=SH, schemaVersionId="sv1", failureReason="DataCatalogTableRegistrationFailed")
    assert world.commit()["commit"]["outcome"] == "noChange"
    assert world.record()["failureReason"] == "DataCatalogTableRegistrationFailed"


def test_a_committing_run_clears_the_generic_run_failure_code(make):
    world = make()
    world.item("/imu/a.csv")
    world.asset_record(failureReason="DataCatalogRunFailed")
    assert world.commit()["commit"]["outcome"] == "committed"
    assert "failureReason" not in world.record()


def test_superseded_items_write_no_row(make):
    world = make()
    first = world.item("/imu/a.csv")
    world.put_source("/imu/a.csv", b"t_ns\n2\n")  # a newer version of the file exists
    result = world.commit()
    assert result["commit"]["counts"]["skippedSuperseded"] == 1
    assert [r for r in world.rows("FILE#") if r["relativeFileKey"] == "/imu/a.csv"] == []
    assert first["versionId"]


def test_failed_items_leave_markers_and_cap_overflow(make):
    world = make()
    world.item("/imu/a.csv")
    world.item("/imu/bad.csv", table=None, status="failed", reason="extractTimeout")
    result = world.commit()
    markers = world.rows("FAILED#")
    assert len(markers) == 1 and markers[0]["failureReason"] == "extractTimeout" and markers[0]["failedAttempts"] == 1
    assert result["commit"]["counts"]["failed"] == 1
    bad = [r for r in world.rows("FILE#") if r["relativeFileKey"] == "/imu/bad.csv"]
    assert bad == []


def test_a_catalogued_version_removes_its_failed_marker(make):
    world = make()
    item = world.item("/imu/a.csv")
    marker = world.keys.failed_record_key("/imu/a.csv", item["versionId"])
    world.states.put_item(Item={"databaseId:assetId": "db1:a1", "recordKey": marker, "relativeFileKey": "/imu/a.csv",
                                "versionId": item["versionId"], "state": "failed"})
    world.commit()
    assert world.row(marker) is None


def test_single_file_run_clears_its_reprocess_marker(make):
    world = make()
    world.item("/imu/a.csv")
    digest = __import__("hashlib").sha1(b"/imu/a.csv").hexdigest()
    world.states.put_item(Item={"databaseId:assetId": "db1:a1", "recordKey": f"REPROCESS#{digest}",
                                "pendingReprocessRunId": "direct", "pendingReprocessSince": "t", "expiresAt": 9})
    world.commit(world.state(relative_key="/imu/a.csv"))
    row = world.row(f"REPROCESS#{digest}")
    assert "pendingReprocessRunId" not in row and row["expiresAt"] == 9


def test_left_for_later_run_sets_coverage_check_due(make):
    world = make()
    world.item("/imu/a.csv")
    world.commit(world.state(counts={"leftForLaterRun": 40}))
    assert world.record()["coverageCheckDue"] is True


def test_the_guard_helper_is_a_conditional_update_and_validates_paths(make):
    world = make()
    module = load_local("guardedCommit")
    assert module.commit_asset_record(world.states, "db1", "a1", 7, {"schemaHash": "h"}, ["openRuns[0]"],
                                      {"openRuns[0].executionId": "exec-1"}) is True
    assert world.record()["generation"] == 8
    assert module.commit_asset_record(world.states, "db1", "a1", 7, {"schemaHash": "h2"}) is False
    with pytest.raises(ValueError):
        module.commit_asset_record(world.states, "db1", "a1", 8, {}, ["a; DROP"])
    with pytest.raises(ValueError):
        module.commit_asset_record(world.states, "db1", "a1", 8, {}, [], {"a b": 1})


def test_the_failed_marker_read_is_bounded_like_the_plan(make):
    world = make()
    module = load_local("guardedCommit")
    failures = load_local("catalogFailures")
    for number in range(5):
        world.states.put_item(Item={"databaseId:assetId": "db1:a1", "recordKey": f"FAILED#{number:040d}#v",
                                    "relativeFileKey": f"/f{number}", "versionId": "v"})
    file_rows, _ = module.read_state_rows(world.states, "db1", "a1", failed_limit=3)
    assert sum(len(rows) for rows in file_rows.values()) == 3
    assert failures.FAILED_MARKERS_MAX == 1000


def test_the_fixture_tables_are_a_valid_schema():
    import json as _json
    parsed = load_local("catalogSchema").parse_catalog_schema(
        _json.dumps({"schemaVersion": 1, "tables": [IMU, LOGS, DATA]}).encode())
    assert [t["name"] for t in parsed["tables"]] == ["imu", "logs", "data"]
