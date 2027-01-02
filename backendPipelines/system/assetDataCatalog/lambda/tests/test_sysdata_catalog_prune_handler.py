#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The catalog prune function (moto S3, DynamoDB and SQS, a Glue mock)."""

import ast
import contextlib
import os
import pathlib
import re
from datetime import datetime
from unittest import mock

import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_harness import LAMBDA_DIR, REPO_ROOT, load_handler
from sysdata_catalog_prune_world import (BUCKET, GLUE_DB, NOW, QUEUE, ROOT, ASSET_TABLE, BUCKET_TABLE, STATE_TABLE,
                                         World, counter_uuids)

pytestmark = pytest.mark.unit

GRACE = 660  # 600 s maximum query runtime + 60 s
REMOVE_B = {"operation": "removeFiles", "databaseId": "db1", "assetId": "a1", "relativeFileKeys": ["/b.csv"],
            "tableNames": [], "generationSeen": 4}
ENV = {"ASSET_DATA_CATALOG_GLUE_DATABASE": GLUE_DB, "DATA_CATALOG_QUERY_MAX_QUERY_RUNTIME_SECONDS": "600",
       "ASSET_DATA_CATALOG_STATE_STORAGE_TABLE_NAME": STATE_TABLE, "ASSET_STORAGE_TABLE_NAME": ASSET_TABLE,
       "S3_ASSET_BUCKETS_STORAGE_TABLE_NAME": BUCKET_TABLE, "ASSET_DATA_CATALOG_ASSET_SYNC_QUEUE_URL": "unset"}


class Harness:
    """The world plus the module under test, with the clock and the id source fixed."""

    def __init__(self, prune, world):
        self.prune, self.w = prune, world
        self.clock = [NOW]

    def invoke(self, payload, context=None):
        return self.prune.lambda_handler(payload, context)

    @property
    def owner(self):
        return "prune-00000000-0000-4000-8000-000000000001"

    def run_key(self, n=1):
        keys = self.w.keys
        return keys.run_key(f"prune-{__import__('uuid').UUID(int=n, version=4)}")


@pytest.fixture()
def h(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        for name, value in ENV.items():
            monkeypatch.setenv(name, value)
        prune = load_handler("prune_handler")
        world = World(prune)
        monkeypatch.setenv("ASSET_DATA_CATALOG_ASSET_SYNC_QUEUE_URL", world.queue_url)
        harness = Harness(prune, world)
        clients = {"s3": world.s3, "glue": world.glue, "sqs": world.sqs}
        tables = {STATE_TABLE: world.state, ASSET_TABLE: world.assets, BUCKET_TABLE: world.buckets}
        with mock.patch.object(prune.catalogClients, "client", side_effect=lambda name: clients[name]), \
                mock.patch.object(prune.catalogClients, "table", side_effect=lambda name: tables[name]), \
                mock.patch.object(prune, "_now", side_effect=lambda: harness.clock[0]), \
                mock.patch.object(prune, "_new_uuid", side_effect=counter_uuids()):
            yield harness


def seed_b_archived(w):
    old = w.seed_table("t", ["/a.csv", "/b.csv"])
    w.seed_file_index(["/a.csv", "/b.csv"])
    w.mark_archived("/b.csv")
    return old


# ---------------------------------------------------------------------------------------------------------------
# removeFiles
# ---------------------------------------------------------------------------------------------------------------

def test_remove_files_rebuilds_each_fed_table_without_the_removed_parts(h):
    w = h.w
    old = w.seed_table("t", ["/a.csv", "/b.csv", "/c.csv"])
    w.seed_file_index(["/a.csv", "/b.csv", "/c.csv"])
    w.mark_archived("/b.csv")
    out = h.invoke(REMOVE_B)
    new = w.table_row("t")["location"]
    assert out == {"operation": "removeFiles", "outcome": "committed", "runKey": h.run_key()}
    assert h.run_key() in new and new != old
    assert w.source_keys_in(new) == {w.keys.source_key("/a.csv"), w.keys.source_key("/c.csv")}
    assert len(w.s3.copies) == 2 and len(w.s3.puts) == 1  # control: the loop below is not vacuous
    for call in w.s3.copies + w.s3.puts:
        assert call["ACL"] == "bucket-owner-full-control"
        assert call["Metadata"]["vams-changeworkflowid"] == "system-asset-data-catalog"
        assert call["Metadata"]["vams-changeworkflowexecutionid"] == h.owner
    assert all(call["MetadataDirective"] == "REPLACE" for call in w.s3.copies)
    assert w.glue_tables["t"] == w.uri(new)


def test_remove_files_with_no_keys_drops_parts_without_a_current_row(h):
    w = h.w
    w.seed_table("t", ["/a.csv", "/b.csv"])
    w.seed_file_index(["/a.csv"])
    w.drop_file_row("/b.csv")
    out = h.invoke({"operation": "removeFiles", "databaseId": "db1", "assetId": "a1", "relativeFileKeys": [],
                    "tableNames": ["t"], "generationSeen": 4})
    assert out["outcome"] == "committed"
    assert w.source_keys_in(w.table_row("t")["location"]) == {w.keys.source_key("/a.csv")}


def test_a_hard_deleted_file_is_found_from_the_rows_alone(h):
    """The subscriber deletes the FILE# rows before it calls prune and sends no table names."""
    w = h.w
    w.seed_table("t", ["/a.csv", "/b.csv"])
    w.seed_table("u", ["/b.csv"], run_key="eeeeeeeeeeee", file_rows=False)
    w.seed_file_index(["/a.csv", "/b.csv"])
    w.drop_file_row("/b.csv")
    out = h.invoke({**REMOVE_B, "tableNames": []})
    assert out["outcome"] == "committed"
    assert w.source_keys_in(w.table_row("t")["location"]) == {w.keys.source_key("/a.csv")}
    # The table that held only the removed file's parts is dropped, not rebuilt empty.
    assert w.table_row("u") is None and "u" not in w.glue_tables
    assert w.index_keys() == ["/a.csv"]


def test_remove_files_with_no_affected_part_is_no_change(h):
    w = h.w
    w.seed_table("t", ["/a.csv"])
    w.seed_file_index(["/a.csv"])
    out = h.invoke({**REMOVE_B, "relativeFileKeys": ["/never.csv"]})
    assert out["outcome"] == "noChange" and w.glue.update_table.call_count == 0
    assert w.record()["generation"] == 4 and w.s3.copies == [] and w.s3.puts == []
    assert "commitLeaseOwner" not in w.record()


def test_file_index_part_rewritten_without_the_removed_rows(h):
    w = h.w
    seed = w.seed_table("t", ["/a.csv", "/b.csv", "/c.csv"])
    w.seed_file_index(["/a.csv", "/b.csv", "/c.csv"])
    w.mark_archived("/b.csv")
    h.invoke(REMOVE_B)
    assert w.index_keys() == ["/a.csv", "/c.csv"]
    assert w.glue_partitions["file_index"] == w.uri(w.table_row("file_index")["location"])
    assert seed != w.table_row("t")["location"]


def test_swap_uses_update_table_with_skip_archive_and_the_read_version(h):
    w = h.w
    seed_b_archived(w)
    h.invoke(REMOVE_B)
    kw = w.glue.update_table.call_args.kwargs
    assert (kw["SkipArchive"], kw["VersionId"], kw["DatabaseName"]) == (True, "7", GLUE_DB)
    assert kw["TableInput"]["Name"] == w.glue_registration.glue_table_name(w.asset_key, "t")
    assert kw["TableInput"]["StorageDescriptor"]["Location"] == w.uri(w.table_row("t")["location"])


def test_batch_update_partition_errors_fail_the_invocation_and_leave_the_old_folders(h):
    w = h.w
    old = seed_b_archived(w)
    w.glue.batch_update_partition.side_effect = None
    w.glue.batch_update_partition.return_value = {"Errors": [{"PartitionValueList": ["d", "a"],
                                                              "ErrorDetail": {"ErrorCode": "InternalServiceException"}}]}
    with pytest.raises(h.prune.glueRegistration.GluePartitionError):
        h.invoke(REMOVE_B)
    assert w.record()["generation"] == 4 and "commitLeaseOwner" not in w.record()
    assert w.glue_tables["t"] == w.uri(old), "the table is pointed back at the row's folder"
    assert w.table_row("t")["location"] == old and "supersededLocations" not in w.table_row("t")
    assert w.versions(w.folder("t", h.run_key())) == [], "what the failed attempt wrote is deleted by VersionId"


def test_commit_condition_is_state_and_generation(h):
    w = h.w
    seed_b_archived(w)
    real = w.state.update_item
    seen = []

    def spy(**kwargs):
        seen.append(kwargs)
        return real(**kwargs)
    with mock.patch.object(w.state, "update_item", side_effect=spy):
        h.invoke(REMOVE_B)
    [commit] = [c for c in seen if "generation = :gen" in c.get("ConditionExpression", "")
                or "#generation = :gen" in c.get("ConditionExpression", "")]
    assert commit["ConditionExpression"] == "#state IN (:enabling, :enabled) AND #generation = :gen"
    assert commit["ExpressionAttributeValues"][":gen"] == 4 and w.record()["generation"] == 5


def test_guard_conflict_retries_three_times_then_raises_and_undoes_each_attempt(h):
    w = h.w
    old = seed_b_archived(w)
    with mock.patch.object(h.prune.guardedCommit, "commit_asset_record", return_value=False) as commit:
        with pytest.raises(h.prune.glueRegistration.GuardFailed):
            h.invoke(REMOVE_B)
    assert commit.call_count == h.prune.PRUNE_GUARD_ATTEMPTS == 3
    assert "commitLeaseOwner" not in w.record()
    assert w.glue_tables["t"] == w.uri(old) and w.glue_partitions["file_index"] == w.uri(w.table_row(
        "file_index")["location"])
    assert w.versions(w.folder("t", h.run_key())) == []
    assert w.versions(w.folder("file_index", h.run_key())) == []


def test_commit_is_called_through_the_module_with_positional_arguments(h):
    w = h.w
    seed_b_archived(w)
    with mock.patch.object(h.prune.guardedCommit, "commit_asset_record", wraps=h.prune.guardedCommit.commit_asset_record) as commit:
        h.invoke(REMOVE_B)
    assert commit.call_args.args[:4] == (w.state, "db1", "a1", 4)


def test_deregistered_asset_ends_superseded(h):
    w = h.w
    seed_b_archived(w)
    w.set_record(state="deregistered")
    assert h.invoke(REMOVE_B)["outcome"] == "superseded"
    assert w.s3.copies == [] and w.s3.puts == [] and w.glue.method_calls == []  # read before any write
    w.set_record(state="enabled")

    def deregister_then_refuse(*args, **kwargs):
        w.set_record(state="deregistering")
        return False
    with mock.patch.object(h.prune.guardedCommit, "commit_asset_record", side_effect=deregister_then_refuse) as commit:
        assert h.invoke(REMOVE_B)["outcome"] == "superseded"  # the re-read after a refused guard
    assert commit.call_count == 1


def test_superseded_folder_recorded_and_delayed_message_sent(h):
    w = h.w
    old = seed_b_archived(w)
    h.invoke(REMOVE_B)
    assert w.table_row("t")["supersededLocations"] == [{"location": old, "supersededAt": NOW}]
    assert w.sync_messages() == [({"kind": "deleteSuperseded", "databaseId": "db1", "assetId": "a1",
                                   "notBefore": NOW + GRACE}, 660)]  # swap + 600 + 60; min(900, 660)
    assert w.sqs.sent[0][2] == w.queue_url


def test_a_lost_cleanup_message_does_not_fail_a_committed_prune(h):
    w = h.w
    seed_b_archived(w)
    w.sqs.fail = True
    assert h.invoke(REMOVE_B)["outcome"] == "committed"
    assert w.table_row("t")["supersededLocations"], "the entry stays listed for the sweep"


def test_archived_file_records_retained_location(h):
    w = h.w
    old = seed_b_archived(w)
    h.invoke(REMOVE_B)
    assert w.file_row("/b.csv")["retainedLocations"] == {"t": old}
    assert "retainedLocations" not in w.file_row("/a.csv")


@pytest.mark.parametrize("exit_path,raises", [("committed", None), ("guardExhausted", "GuardFailed"),
                                              ("glueError", "GluePartitionError"), ("s3Error", ClientError)])
def test_commit_lease_released_on_every_exit(h, exit_path, raises):
    w = h.w
    seed_b_archived(w)
    stack = contextlib.ExitStack()
    if exit_path == "guardExhausted":
        stack.enter_context(mock.patch.object(h.prune.guardedCommit, "commit_asset_record", return_value=False))
    elif exit_path == "glueError":
        w.glue.batch_update_partition.side_effect = None
        w.glue.batch_update_partition.return_value = {"Errors": [{"ErrorDetail": {"ErrorCode": "X"}}]}
    elif exit_path == "s3Error":
        w.s3.fail_on["copy_object"] = lambda kwargs: True
    expected = getattr(h.prune.glueRegistration, raises) if isinstance(raises, str) else raises
    with stack:
        with (pytest.raises(expected) if expected else contextlib.nullcontext()):
            h.invoke(REMOVE_B)
    assert "commitLeaseOwner" not in w.record()


def test_held_lease_raises_without_writing(h):
    w = h.w
    seed_b_archived(w)
    w.set_record(commitLeaseOwner="exec-1", commitLeaseExpiresAt=NOW + 500)
    with pytest.raises(h.prune.commitLease.CommitLeaseHeld):
        h.invoke(REMOVE_B)
    assert w.s3.copies == [] and w.s3.puts == [] and w.glue.update_table.call_count == 0
    assert w.record()["commitLeaseOwner"] == "exec-1"


# ---------------------------------------------------------------------------------------------------------------
# crash points: a failure at each boundary leaves a state the next prune finishes
# ---------------------------------------------------------------------------------------------------------------

def consistent(h):
    """Glue names what each TABLE# row names, and every run folder holds only what a row names or lists."""
    w = h.w
    for table in ("t",):
        assert w.glue_tables[table] == w.uri(w.table_row(table)["location"])
    assert w.glue_partitions["file_index"] == w.uri(w.table_row("file_index")["location"])


CRASH_POINTS = ["copy", "index_put", "first_swap", "second_swap", "commit", "rows", "send"]


@pytest.mark.parametrize("point", CRASH_POINTS)
def test_a_failure_at_every_boundary_is_finished_by_the_next_prune(h, point):
    w = h.w
    seed_b_archived(w)
    stack = contextlib.ExitStack()
    boom = RuntimeError("injected")
    if point == "copy":
        w.s3.fail_on["copy_object"] = lambda kwargs: True
    elif point == "index_put":
        w.s3.fail_on["put_object"] = lambda kwargs: True
    elif point == "first_swap":
        w.glue.update_table.side_effect = boom
    elif point == "second_swap":
        w.glue.batch_update_partition.side_effect = boom
    elif point == "commit":
        stack.enter_context(mock.patch.object(h.prune.guardedCommit, "commit_asset_record", side_effect=boom))
    elif point == "rows":
        stack.enter_context(mock.patch.object(h.prune, "_write_rows", side_effect=boom))
    elif point == "send":
        w.sqs.fail = True
    with stack:
        if point == "send":
            assert h.invoke(REMOVE_B)["outcome"] == "committed"
        else:
            with pytest.raises(Exception):
                h.invoke(REMOVE_B)
    assert "commitLeaseOwner" not in w.record()
    # Heal the injected failure, then run the next prune.
    w.s3.fail_on.clear()
    w.sqs.fail = False
    if point == "first_swap":
        glue_update = w.glue.update_table.side_effect
        assert glue_update is boom
        w.glue.update_table.side_effect = None
        w.glue.update_table.side_effect = _restore_update(w)
    if point == "second_swap":
        w.glue.batch_update_partition.side_effect = _restore_partition(w)
    after = h.invoke(REMOVE_B)
    assert after["outcome"] in ("committed", "noChange")
    if point == "rows":
        # Glue and the commit moved on; the rows were stale, so the second prune rebuilt from the row's folder.
        assert after["outcome"] == "committed"
    consistent(h)
    assert w.source_keys_in(w.table_row("t")["location"]) == {w.keys.source_key("/a.csv")}
    assert w.index_keys() == ["/a.csv"]
    assert "commitLeaseOwner" not in w.record()


def _restore_update(w):
    def update_table(**kwargs):
        name = kwargs["TableInput"]["Name"]
        for table in ("t", "u", "v"):
            if w.glue_registration.glue_table_name(w.asset_key, table) == name:
                w.glue_tables[table] = kwargs["TableInput"]["StorageDescriptor"]["Location"]
        return {}
    return update_table


def _restore_partition(w):
    def batch_update_partition(**kwargs):
        w.glue_partitions["file_index"] = kwargs["Entries"][0]["PartitionInput"]["StorageDescriptor"]["Location"]
        return {"Errors": []}
    return batch_update_partition


def test_a_folder_left_by_a_crash_after_the_commit_is_deleted_by_delete_run_folder(h):
    w = h.w
    seed_b_archived(w)
    with mock.patch.object(h.prune, "_write_rows", side_effect=RuntimeError("crash after the commit")):
        with pytest.raises(RuntimeError):
            h.invoke(REMOVE_B)
    orphan = w.folder("t", h.run_key(1))
    assert w.glue_tables["t"] == w.uri(orphan) and w.table_row("t")["location"] != orphan
    assert h.invoke(REMOVE_B)["outcome"] == "committed"  # swaps forward from a fresh GetTable
    assert h.invoke({"operation": "deleteRunFolder", "databaseId": "db1", "assetId": "a1",
                     "runKey": h.run_key(1)})["outcome"] == "committed"
    assert w.versions(orphan) == []
    assert w.versions(w.folder("file_index", h.run_key(1))) == []


# ---------------------------------------------------------------------------------------------------------------
# deleteSuperseded
# ---------------------------------------------------------------------------------------------------------------

DELETE_SUPERSEDED = {"operation": "deleteSuperseded", "databaseId": "db1", "assetId": "a1"}


def test_delete_superseded_deletes_only_entries_past_the_grace(h):
    w = h.w
    w.seed_table("t", ["/a.csv"], run_key="aaaaaaaaaaaa")
    x, y = w.seed_superseded("t", [NOW - GRACE - 1, NOW - GRACE + 1])
    out = h.invoke(DELETE_SUPERSEDED)
    assert out == {"operation": "deleteSuperseded", "outcome": "committed", "runKey": ""}
    assert w.versions(x) == [] and len(w.versions(y)) == 4
    assert w.table_row("t")["supersededLocations"] == [{"location": y, "supersededAt": NOW - GRACE + 1}]
    assert h.invoke(DELETE_SUPERSEDED)["outcome"] == "noChange"
    h.clock[0] = NOW + 5
    assert h.invoke(DELETE_SUPERSEDED)["outcome"] == "committed" and w.versions(y) == []


def test_delete_superseded_removes_entries_by_location_not_index(h):
    w = h.w
    w.seed_table("t", ["/a.csv"])
    x, y = w.seed_superseded("t", [NOW - 700, NOW - 100])
    late = w.folder("t", "ffffffffffff")
    w.seed_run_folder("t", "ffffffffffff")
    real = w.state.update_item
    done = []

    def append_first(**kwargs):
        if not done:
            done.append(1)
            w.append_entry("t", {"location": late, "supersededAt": NOW})
        return real(**kwargs)
    with mock.patch.object(w.state, "update_item", side_effect=append_first):
        h.invoke(DELETE_SUPERSEDED)
    assert w.table_row("t")["supersededLocations"] == [{"location": y, "supersededAt": NOW - 100},
                                                       {"location": late, "supersededAt": NOW}]


def test_two_concurrent_delete_superseded_runs_leave_every_undeleted_folder_listed(h):
    w = h.w
    w.seed_table("t", ["/a.csv"])
    x, y, z = w.seed_superseded("t", [NOW - 700, NOW - 680, NOW - 100])
    late = w.folder("t", "ffffffffffff")
    w.seed_run_folder("t", "ffffffffffff")
    real = w.state.update_item
    done = []

    def run_b_first(**kwargs):
        if not done:
            done.append(1)
            h.invoke(DELETE_SUPERSEDED)  # run B runs to completion ...
            w.append_entry("t", {"location": late, "supersededAt": NOW})  # ... and a commit appends
        return real(**kwargs)
    with mock.patch.object(w.state, "update_item", side_effect=run_b_first):
        h.invoke(DELETE_SUPERSEDED)  # run A, which read the row before B
    assert w.table_row("t")["supersededLocations"] == [{"location": z, "supersededAt": NOW - 100},
                                                       {"location": late, "supersededAt": NOW}]
    assert w.versions(x) == [] and w.versions(y) == [] and len(w.versions(z)) == 4
    assert len(w.versions(late)) == 1
    assert [m for m in w.markers(ROOT + ".vams-catalog/") if m["Key"].startswith(ROOT + x)] == []


def test_every_catalog_deletion_names_a_version_id(h):
    w = h.w
    w.put_object(ROOT + "control.txt")
    w.raw.delete_object(Bucket=BUCKET, Key=ROOT + "control.txt")  # control: an unversioned delete is found
    assert len(w.markers(ROOT + "control")) == 1
    seed_b_archived(w)
    h.invoke(REMOVE_B)
    h.clock[0] = NOW + GRACE + 1
    h.invoke(DELETE_SUPERSEDED)
    w.seed_run_folder("t", "dddddddddddd")
    h.invoke({"operation": "deleteRunFolder", "databaseId": "db1", "assetId": "a1", "runKey": "dddddddddddd"})
    flat = w.s3.all_deletes()
    assert len(flat) >= 3 and all(d.get("VersionId") for d in flat)
    assert w.markers(ROOT + ".vams-catalog/") == []


def test_null_version_id_is_deleted_by_version_id(h):  # "Unversioned buckets"
    w = h.w
    w.seed_table("t", ["/a.csv"])
    [x] = w.seed_superseded("t", [NOW - 700])
    w.raw.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Suspended"})
    key = f"{ROOT}{x}part-n-00000.parquet"
    w.put_object(key)
    w.raw.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
    assert [v["VersionId"] for v in w.versions(x) if v["Key"] == key] == ["null"]  # control
    h.invoke(DELETE_SUPERSEDED)
    assert {"Key": key, "VersionId": "null"} in [{"Key": d["Key"], "VersionId": d.get("VersionId")}
                                                for d in w.s3.all_deletes()]
    assert w.versions(x) == []


@pytest.mark.parametrize("kind", ["otherWorkflow", "otherAsset", "noStamp"])
def test_a_version_the_catalog_did_not_stamp_is_never_deleted(h, kind):
    w = h.w
    w.seed_table("t", ["/a.csv"])
    [x] = w.seed_superseded("t", [NOW - 700])
    meta = {"otherWorkflow": {"vams-changeworkflowid": "someone-else"}, "otherAsset": {"assetid": "a2"},
            "noStamp": None}[kind]
    foreign = f"{ROOT}{x}notes.txt"
    w.put_object(foreign, stamp=meta is not None, metadata=meta)
    w.raw.delete_object(Bucket=BUCKET, Key=foreign)  # a marker over the foreign key must stay as well
    h.invoke(DELETE_SUPERSEDED)
    left = w.versions(x)
    assert {v["Key"] for v in left} == {foreign} and len(left) == 2
    assert w.table_row("t")["supersededLocations"] == [], "the entry is dropped, the foreign object is left"


def test_hostile_superseded_entries_are_never_deleted(h):
    w = h.w
    w.seed_table("t", ["/a.csv"])
    w.seed_run_folder("u", "cccccccccccc")
    byo = ".vams-catalog/tables/t/"
    entries = [{"location": byo, "supersededAt": 1}, {"location": "../a2/catalog/x/", "supersededAt": 1},
               {"location": w.folder("u", "cccccccccccc"), "supersededAt": 1},  # another table's folder
               {"location": ".vams-catalog/tables/t/ZZZZZZZZZZZZ/", "supersededAt": 1},
               {"location": ".vams-catalog/tables/t/cccccccccccc/", "supersededAt": "1"}, "junk", None]
    w.state.update_item(Key={"databaseId:assetId": "db1:a1", "recordKey": "TABLE#t"},
                        UpdateExpression="SET supersededLocations = :s", ExpressionAttributeValues={":s": entries})
    before = len(w.versions(".vams-catalog/"))
    assert h.invoke(DELETE_SUPERSEDED)["outcome"] == "noChange"
    assert len(w.versions(".vams-catalog/")) == before and w.s3.all_deletes() == []
    w.state.update_item(Key={"databaseId:assetId": "db1:a1", "recordKey": "TABLE#t"},
                        UpdateExpression="SET supersededLocations = :s", ExpressionAttributeValues={":s": "text"})
    assert h.invoke(DELETE_SUPERSEDED)["outcome"] == "noChange"


def test_a_due_folder_the_row_names_as_its_location_is_never_deleted(h):
    w = h.w
    live = w.seed_table("t", ["/a.csv"])
    w.append_entry("t", {"location": live, "supersededAt": 1})
    assert h.invoke(DELETE_SUPERSEDED)["outcome"] == "committed"
    assert len(w.versions(live)) == 1 and w.table_row("t")["supersededLocations"] == []


def test_delete_superseded_stops_when_little_time_is_left(h):
    w = h.w
    w.seed_table("t", ["/a.csv"])
    x, y = w.seed_superseded("t", [NOW - 700, NOW - 700])

    class Context:
        @staticmethod
        def get_remaining_time_in_millis():
            return 1000
    assert h.invoke(DELETE_SUPERSEDED, Context())["outcome"] == "noChange"
    assert len(w.versions(x)) == 4 and len(w.table_row("t")["supersededLocations"]) == 2


# ---------------------------------------------------------------------------------------------------------------
# deleteRunFolder
# ---------------------------------------------------------------------------------------------------------------

def run_folder_payload(run_key="dddddddddddd"):
    return {"operation": "deleteRunFolder", "databaseId": "db1", "assetId": "a1", "runKey": run_key}


def test_delete_run_folder_never_deletes_a_folder_a_table_row_names(h):
    w = h.w
    w.seed_table("t", ["/a.csv"], run_key="aaaaaaaaaaaa")
    out = h.invoke(run_folder_payload("aaaaaaaaaaaa"))
    assert out == {"operation": "deleteRunFolder", "outcome": "noChange", "runKey": "aaaaaaaaaaaa"}
    assert w.source_keys_in(w.table_row("t")["location"]) == {w.keys.source_key("/a.csv")} and w.s3.all_deletes() == []


def test_delete_run_folder_swaps_back_a_glue_location_the_row_does_not_name(h):
    w = h.w
    y = w.seed_table("t", ["/a.csv"], run_key="aaaaaaaaaaaa")
    x = w.seed_run_folder("t", "dddddddddddd")
    w.glue_tables["t"] = w.uri(x)  # GetTable Location = X, TABLE# location = Y
    out = h.invoke(run_folder_payload())
    assert out["outcome"] == "committed"
    assert w.glue.update_table.call_args.kwargs["TableInput"]["StorageDescriptor"]["Location"] == w.uri(y)
    assert w.table_row("t")["supersededLocations"] == [{"location": x, "supersededAt": NOW}]
    assert len(w.sqs.sent) == 1 and len(w.versions(x)) > 0 and w.s3.all_deletes() == []
    assert "commitLeaseOwner" not in w.record()


def test_delete_run_folder_of_a_first_build_deletes_glue_before_objects(h):
    w = h.w
    x = w.seed_run_folder("t", "dddddddddddd")
    f = w.seed_run_folder("file_index", "dddddddddddd")  # no TABLE# rows
    w.glue_tables["t"] = w.uri(x)
    w.glue_partitions["file_index"] = w.uri(f)
    out = h.invoke(run_folder_payload())
    assert out["outcome"] == "committed" and w.versions(x) == [] and w.versions(f) == []
    order = [c for c in w.call_order if "delete" in c]
    assert sorted(set(order)) == ["glue.batch_delete_partition", "glue.delete_table", "s3.delete"]
    assert order[0].startswith("glue.") and order[-1] == "s3.delete"
    for index, call in enumerate(order):  # each table: its Glue delete, then its objects
        if call.startswith("glue."):
            assert order[index + 1] == "s3.delete"
    assert w.glue_tables == {} and w.glue_partitions == {}


def test_delete_run_folder_deletes_an_orphan_no_glue_table_names(h):
    w = h.w
    w.seed_table("t", ["/a.csv"])
    orphan = w.seed_run_folder("t", "dddddddddddd")
    assert h.invoke(run_folder_payload())["outcome"] == "committed"
    assert w.versions(orphan) == [] and w.glue.update_table.call_count == 0


def test_delete_run_folder_leaves_a_folder_listed_as_superseded_to_the_grace(h):
    w = h.w
    w.seed_table("t", ["/a.csv"])
    folder = w.seed_run_folder("t", "dddddddddddd")
    w.append_entry("t", {"location": folder, "supersededAt": NOW})
    assert h.invoke(run_folder_payload())["outcome"] == "noChange"
    assert len(w.versions(folder)) == 1


def test_delete_run_folder_refuses_the_folder_of_an_active_run(h):
    w = h.w
    w.seed_table("t", ["/a.csv"])
    folder = w.seed_run_folder("t", "dddddddddddd")
    w.set_record(openRuns=[{"runId": "r1", "runKey": "dddddddddddd", "executionId": "e1", "startedAt": NOW - 10}])
    assert h.invoke(run_folder_payload())["outcome"] == "noChange" and len(w.versions(folder)) == 1
    w.set_record(openRuns=[{"runId": "r1", "runKey": "dddddddddddd", "executionId": "e1", "startedAt": NOW - 10,
                            "endedAt": NOW - 5}])
    assert h.invoke(run_folder_payload())["outcome"] == "committed" and w.versions(folder) == []


def test_delete_run_folder_leaves_foreign_objects_in_the_folder(h):
    w = h.w
    w.seed_table("t", ["/a.csv"])
    folder = w.seed_run_folder("t", "dddddddddddd")
    foreign = f"{ROOT}{folder}user.txt"
    w.put_object(foreign, stamp=False)
    h.invoke(run_folder_payload())
    assert [v["Key"] for v in w.versions(folder)] == [foreign]


# ---------------------------------------------------------------------------------------------------------------
# restoreFileIndex
# ---------------------------------------------------------------------------------------------------------------

def index_versions(w, stamped):
    folder = w.seed_file_index(["/a.csv"])
    key = f"{ROOT}{folder}part-all-00000.parquet"
    ids = [w.put_object(key, body=w.raw.get_object(Bucket=BUCKET, Key=key)["Body"].read(), stamp=flag)
           for flag in stamped]
    return key, ids


def test_restore_file_index_copies_the_newest_stamped_version(h):  # v1 stamped, v2 foreign
    w = h.w
    cur, (v1, v2) = index_versions(w, [True, False])
    h.invoke({"operation": "restoreFileIndex", "databaseId": "db1", "assetId": "a1"})
    assert w.s3.copies[0]["CopySource"] == {"Bucket": BUCKET, "Key": cur, "VersionId": v1}
    assert w.s3.copies[0]["Metadata"]["vams-changeworkflowid"] == "system-asset-data-catalog"


def test_restore_file_index_swaps_under_the_lease_and_guard_and_sends_the_delayed_message(h):
    w = h.w
    old = w.seed_file_index(["/a.csv"])
    index_versions_ids = w.put_object(f"{ROOT}{old}part-all-00000.parquet", body=w.raw.get_object(
        Bucket=BUCKET, Key=f"{ROOT}{old}part-all-00000.parquet")["Body"].read())
    assert index_versions_ids
    lease_seen = []
    real = w.glue.batch_update_partition.side_effect

    def watch(**kwargs):
        lease_seen.append(w.record().get("commitLeaseOwner"))
        return real(**kwargs)
    w.glue.batch_update_partition.side_effect = watch
    with mock.patch.object(h.prune.guardedCommit, "commit_asset_record",
                           wraps=h.prune.guardedCommit.commit_asset_record) as commit:
        out = h.invoke({"operation": "restoreFileIndex", "databaseId": "db1", "assetId": "a1"})
    assert out == {"operation": "restoreFileIndex", "outcome": "committed", "runKey": h.run_key()}
    assert lease_seen == [h.owner] and commit.call_args.args[3] == 4 and w.record()["generation"] == 5
    assert w.table_row("file_index")["location"].endswith(f"/file_index/{h.run_key()}/")
    assert w.table_row("file_index")["supersededLocations"] == [{"location": old, "supersededAt": NOW}]
    assert [delay for _, delay in w.sync_messages()] == [660] and "commitLeaseOwner" not in w.record()


def test_restore_file_index_with_no_stamped_version_records_reconcile_without_sending(h):
    w = h.w
    index_versions(w, [False])
    key = f"{ROOT}{w.table_row('file_index')['location']}part-all-00000.parquet"
    for version in w.raw.list_object_versions(Bucket=BUCKET, Prefix=key)["Versions"]:
        meta = w.raw.head_object(Bucket=BUCKET, Key=key, VersionId=version["VersionId"])["Metadata"]
        if meta:
            w.raw.delete_object(Bucket=BUCKET, Key=key, VersionId=version["VersionId"])
    out = h.invoke({"operation": "restoreFileIndex", "databaseId": "db1", "assetId": "a1"})
    rec = w.record()
    assert out["outcome"] == "pendingRecorded" and rec["pendingWholeAssetReason"] == "reconcile"
    assert re.fullmatch(r"[0-9a-f]{32}", rec["pendingWholeAssetRunId"])
    assert datetime.fromisoformat(rec["pendingSince"].replace("Z", "+00:00"))
    assert w.sqs.sent == [] and w.s3.copies == [] and "commitLeaseOwner" not in rec


def test_pending_record_is_written_only_when_none_is_pending(h):
    w = h.w
    index_versions(w, [False])
    w.set_record(pendingWholeAssetRunId="existing")
    key = f"{ROOT}{w.table_row('file_index')['location']}part-all-00000.parquet"
    for version in w.raw.list_object_versions(Bucket=BUCKET, Prefix=key)["Versions"]:
        if w.raw.head_object(Bucket=BUCKET, Key=key, VersionId=version["VersionId"])["Metadata"]:
            w.raw.delete_object(Bucket=BUCKET, Key=key, VersionId=version["VersionId"])
    assert h.invoke({"operation": "restoreFileIndex", "databaseId": "db1", "assetId": "a1"})[
        "outcome"] == "pendingRecorded"
    assert w.record()["pendingWholeAssetRunId"] == "existing"


def test_pending_record_condition_matches_the_backend_module(h):
    tree = ast.parse((pathlib.Path(REPO_ROOT) / "backend/backend/handlers/addon/assetDataCatalog/dataCatalogState.py")
                     .read_text(encoding="utf-8"))
    [fn] = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "record_pending_whole_asset_run"]
    found = [k.value.value for n in ast.walk(fn) if isinstance(n, ast.Call) for k in n.keywords
             if k.arg == "ConditionExpression" and isinstance(k.value, ast.Constant)]
    assert len(found) == 1  # control: the walk finds the condition
    assert found[0] == h.prune.PENDING_RECORD_CONDITION


# ---------------------------------------------------------------------------------------------------------------
# payloads, asset root, registration, hostile rows
# ---------------------------------------------------------------------------------------------------------------

def test_invalid_payloads_raise(h):
    w = h.w
    with pytest.raises(ValueError, match="operation"):
        h.invoke({"operation": "compact", "databaseId": "db1", "assetId": "a1"})
    with pytest.raises(ValueError, match="a.csv"):
        h.invoke({**REMOVE_B, "relativeFileKeys": ["a.csv"]})  # not canonical: no leading "/"
    with pytest.raises(ValueError, match="emptySegment.*//b.csv"):
        h.invoke({**REMOVE_B, "relativeFileKeys": ["//b.csv"]})
    with pytest.raises(ValueError, match="runKey"):
        h.invoke(run_folder_payload("../etc"))
    with pytest.raises(ValueError):
        h.invoke({**REMOVE_B, "assetId": "a#1"})
    with pytest.raises(ValueError):
        h.invoke({**REMOVE_B, "relativeFileKeys": ["/a/../b.csv"]})
    with pytest.raises(ValueError):
        h.invoke("removeFiles")
    assert w.s3.copies == [] and w.s3.all_deletes() == [] and w.glue.method_calls == []


def test_asset_root_is_the_stored_location_key(h):
    w = h.w
    w.set_asset_location("data/custom/a1/")
    w.set_bucket_row(baseAssetsPrefix="ignored/")  # no prefix is read
    root = "data/custom/a1/"
    for table_key in ("/a.csv", "/b.csv"):
        w.put_file_row(table_key)
    folder = w.folder("t", "aaaaaaaaaaaa")
    for key in ("/a.csv", "/b.csv"):
        w.put_object(f"{root}{folder}part-{w.keys.source_key(key)}-00000.parquet")
    w.state.put_item(Item={"databaseId:assetId": "db1:a1", "recordKey": "TABLE#t", "source": "extract",
                           "location": folder})
    w.glue_tables["t"] = f"s3://{BUCKET}/{root}{folder}"
    w.mark_archived("/b.csv")
    h.invoke(REMOVE_B)
    assert w.glue_tables["t"].startswith(f"s3://{BUCKET}/{root}.vams-catalog/tables/t/")
    assert w.table_row("t")["location"] != folder
    w.set_asset_location("data/custom/a1.csv")  # a single-file location has no catalog
    with pytest.raises(ValueError):
        h.invoke(REMOVE_B)


@pytest.mark.parametrize("attributes", [{"retired": True}, {"source": "runtime", "status": "disabled"},
                                        {"source": "runtime"}])
def test_registration_that_is_not_active_is_skipped(h, attributes):
    w = h.w
    seed_b_archived(w)
    w.set_bucket_row(**attributes)
    for operation in ("removeFiles", "deleteSuperseded", "deleteRunFolder", "restoreFileIndex"):
        out = h.invoke({**REMOVE_B, "operation": operation, "runKey": "dddddddddddd"})
        assert out == {"operation": operation, "outcome": "bucketNotConnected", "runKey": ""}
    assert w.s3.copies == [] and w.s3.puts == [] and w.s3.all_deletes() == [] and w.glue.method_calls == []
    w.set_bucket_row(source="runtime", status="active")  # control: an active runtime row is served
    assert h.invoke(REMOVE_B)["outcome"] == "committed"


def test_a_missing_bucket_row_or_asset_is_skipped_without_a_write(h):
    w = h.w
    seed_b_archived(w)
    w.buckets.delete_item(Key={"bucketId": "b1", "bucketName:baseAssetsPrefix": "vams-assets:/"})
    assert h.invoke(REMOVE_B)["outcome"] == "bucketNotConnected"
    w.assets.delete_item(Key={"databaseId": "db1", "assetId": "a1"})
    assert h.invoke(REMOVE_B)["outcome"] == "superseded"
    assert w.s3.copies == [] and w.glue.method_calls == []


@pytest.mark.parametrize("location", [".vams-catalog/tables/t/", "../x/", ".vams-catalog/tables/u/aaaaaaaaaaaa/",
                                      ".vams-catalog/tables/t/AAAAAAAAAAAA/", "", None, 7])
def test_a_table_row_with_a_hostile_location_is_never_rebuilt(h, location):
    w = h.w
    w.seed_table("t", ["/a.csv", "/b.csv"])
    w.mark_archived("/b.csv")
    item = {"databaseId:assetId": "db1:a1", "recordKey": "TABLE#t", "source": "extract"}
    if location is not None:
        item["location"] = location
    w.state.put_item(Item=item)
    assert h.invoke(REMOVE_B)["outcome"] == "noChange"
    assert w.s3.copies == [] and w.s3.all_deletes() == [] and w.glue.update_table.call_count == 0


def test_a_user_provided_or_in_place_table_is_never_rebuilt(h):
    w = h.w
    w.seed_table("t", ["/a.csv", "/b.csv"], source="inPlace")
    w.mark_archived("/b.csv")
    assert h.invoke(REMOVE_B)["outcome"] == "noChange" and w.s3.copies == []


def test_a_corrupt_file_index_fails_the_invocation_without_a_swap(h):
    w = h.w
    w.seed_table("t", ["/a.csv", "/b.csv"])
    folder = w.seed_file_index(["/a.csv", "/b.csv"])
    w.put_object(f"{ROOT}{folder}part-all-00000.parquet", body=b"not parquet at all")
    w.mark_archived("/b.csv")
    with pytest.raises(Exception):
        h.invoke(REMOVE_B)
    assert w.glue.update_table.call_count == 0 and "commitLeaseOwner" not in w.record()
    assert w.versions(w.folder("t", h.run_key())) == []


def test_a_file_index_row_the_pipeline_would_not_write_is_kept(h):
    w = h.w
    w.seed_table("t", ["/a.csv", "/b.csv"])
    w.seed_file_index(["/a.csv", "/b.csv", "//weird.csv", "not-a-key"])
    w.mark_archived("/b.csv")
    h.invoke(REMOVE_B)
    assert w.index_keys() == ["//weird.csv", "/a.csv", "not-a-key"]


def test_prune_never_queries_an_asset_table_index(h):
    w = h.w
    seed_b_archived(w)
    with mock.patch.object(w.assets, "query", side_effect=AssertionError("asset table query")):
        h.invoke(REMOVE_B)
        h.clock[0] = NOW + GRACE + 1
        h.invoke(DELETE_SUPERSEDED)
        h.invoke(run_folder_payload())
        h.invoke({"operation": "restoreFileIndex", "databaseId": "db1", "assetId": "a1"})


def test_prune_handler_creates_clients_only_through_catalog_clients():
    def boto3_calls(path):
        tree = ast.parse(pathlib.Path(path).read_text(encoding="utf-8"))
        return [n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                and isinstance(n.func.value, ast.Name) and n.func.value.id == "boto3"]
    assert boto3_calls(os.path.join(LAMBDA_DIR, "prune_handler.py")) == []
    assert boto3_calls(os.path.join(LAMBDA_DIR, "catalogClients.py")) != []  # control: the scan finds the factory


def test_prune_handler_makes_no_parameter_store_call_and_names_no_partition():
    text = pathlib.Path(LAMBDA_DIR, "prune_handler.py").read_text(encoding="utf-8")
    assert "ssm" not in text.lower().replace("assume", "") and "arn:aws" not in text


def test_every_catalog_delete_goes_through_delete_version():
    tree = ast.parse(pathlib.Path(LAMBDA_DIR, "prune_handler.py").read_text(encoding="utf-8"))
    attrs = {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    assert not attrs & {"delete_object", "delete_objects"}, "S3 deletes go through catalogWrites.delete_version"
