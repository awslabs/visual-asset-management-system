#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The swap-back failure, the empty Glue folder, the liveness gate of deleteSuperseded, the folder
shape guard, the lease-first re-check, the time reserve and the advisory generation."""

from unittest import mock

import pytest

from sysdata_catalog_prune_world import NOW, ROOT
from test_sysdata_catalog_prune_handler import (DELETE_SUPERSEDED, REMOVE_B, _restore_update, h,  # noqa: F401
                                                run_folder_payload, seed_b_archived)

pytestmark = pytest.mark.unit


def fail_swap_and_swap_back(w):
    """The first table swap succeeds, the partition swap fails, and so does every swap-back."""
    real = _restore_update(w)
    calls = {"n": 0}

    def flaky(**kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return real(**kwargs)
        raise RuntimeError("glue down")
    w.glue.update_table.side_effect = flaky
    w.glue.batch_update_partition.side_effect = RuntimeError("partition boom")
    return real


def test_a_failed_swap_back_keeps_the_new_folders_objects_and_delete_run_folder_heals_it(h):
    w = h.w
    old = seed_b_archived(w)
    real = fail_swap_and_swap_back(w)
    with pytest.raises(Exception):
        h.invoke(REMOVE_B)
    new = w.folder("t", h.run_key())
    assert w.glue_tables["t"] == w.uri(new), "Glue is still on the new folder"
    assert len(w.versions(new)) > 0, "so its parts must still be there"
    assert w.table_row("t")["location"] == old
    w.glue.update_table.side_effect = real  # Glue recovers
    out = h.invoke(run_folder_payload(h.run_key()))
    assert out["outcome"] == "committed" and w.glue_tables["t"] == w.uri(old)
    assert w.table_row("t")["supersededLocations"] == [{"location": new, "supersededAt": NOW}]
    assert len(w.versions(new)) > 0, "the grace applies before deleteSuperseded deletes it"
    h.clock[0] = NOW + 661
    h.invoke(DELETE_SUPERSEDED)
    assert w.versions(new) == []


def test_a_successful_swap_back_still_deletes_the_new_objects(h):  # control for the swap-back failure
    w = h.w
    seed_b_archived(w)
    w.glue.batch_update_partition.side_effect = RuntimeError("partition boom")
    with pytest.raises(Exception):
        h.invoke(REMOVE_B)
    assert w.versions(w.folder("t", h.run_key())) == []


def test_delete_run_folder_swaps_back_a_glue_location_that_names_an_empty_folder(h):
    w = h.w
    y = w.seed_table("t", ["/a.csv"], run_key="aaaaaaaaaaaa")
    empty = w.folder("t", "dddddddddddd")
    w.glue_tables["t"] = w.uri(empty)
    assert w.versions(empty) == []
    out = h.invoke(run_folder_payload())
    assert out["outcome"] == "committed" and w.glue_tables["t"] == w.uri(y)
    assert "supersededLocations" not in w.table_row("t") and w.sqs.sent == []
    assert h.invoke(run_folder_payload())["outcome"] == "noChange"  # healed: nothing left to do


def test_delete_superseded_is_gated_on_the_live_state(h):
    w = h.w
    w.seed_table("t", ["/a.csv"])
    [x] = w.seed_superseded("t", [NOW - 700])
    w.set_record(state="deregistering")
    assert h.invoke(DELETE_SUPERSEDED)["outcome"] == "superseded"
    assert len(w.versions(x)) == 4 and w.s3.all_deletes() == []
    w.set_record(state="enabled")  # control: the same folder is deleted once the asset is live
    assert h.invoke(DELETE_SUPERSEDED)["outcome"] == "committed" and w.versions(x) == []


def _ctx(h, root=ROOT):
    ctx = h.prune._Ctx({"operation": "deleteSuperseded", "databaseId": "db1", "assetId": "a1", "relativeFileKeys": [],
                        "tableNames": [], "runKey": ""}, None)
    ctx.bucket, ctx.root = "vams-assets", root
    return ctx


@pytest.mark.parametrize("folder", ["a1/.vams-catalog/", "a1/.vams-catalog/tables/", "a1/.vams-catalog/tables/t/",
                                    "a1/.vams-catalog/tables/t/aaaaaaaaaaaa", "a1/.vams-catalog/tables/t/AAAAAAAAAAAA/",
                                    "a1/.vams-catalog/tables/t/aaaaaaaaaaaa/sub/", "a1/other/tables/t/aaaaaaaaaaaa/",
                                    "a2/.vams-catalog/tables/t/aaaaaaaaaaaa/", "", "a1/", "a1/.vams-catalog/tables/../x/aaaaaaaaaaaa/"])
def test_delete_folder_refuses_everything_but_a_run_folder(h, folder):
    w = h.w
    w.put_object(ROOT + ".vams-catalog/tables/t/user-file.csv", stamp=False)
    w.put_object(ROOT + ".vams-catalog/tables/t/aaaaaaaaaaaa/part-all-00000.parquet")
    with pytest.raises(ValueError, match="run folders"):
        h.prune._delete_folder(_ctx(h), folder)
    assert w.s3.all_deletes() == []


def test_delete_folder_accepts_a_run_folder(h):  # control for the folder check
    w = h.w
    folder = w.seed_run_folder("t", "aaaaaaaaaaaa")
    assert h.prune._delete_folder(_ctx(h), ROOT + folder)[0] == 1 and w.versions(folder) == []


def test_delete_run_folder_rechecks_open_runs_under_the_lease(h):
    w = h.w
    w.seed_table("t", ["/a.csv"])
    folder = w.seed_run_folder("t", "dddddddddddd")
    real = h.prune.commitLease.acquire_commit_lease

    def acquire_then_a_run_opens(*args, **kwargs):
        real(*args, **kwargs)
        w.set_record(openRuns=[{"runId": "r", "runKey": "dddddddddddd", "executionId": "e", "startedAt": NOW - 5}])
    with mock.patch.object(h.prune.commitLease, "acquire_commit_lease", side_effect=acquire_then_a_run_opens):
        out = h.invoke(run_folder_payload())
    assert out["outcome"] == "noChange" and len(w.versions(folder)) == 1
    assert "commitLeaseOwner" not in w.record()


def test_remove_files_stops_before_a_table_when_little_time_is_left_and_the_next_prune_continues(h):
    w = h.w
    w.seed_table("t", ["/a.csv", "/b.csv"])
    w.seed_table("u", ["/a.csv", "/b.csv"], run_key="eeeeeeeeeeee", file_rows=False)
    w.seed_file_index(["/a.csv", "/b.csv"])
    w.mark_archived("/b.csv")
    answers = iter([10_000_000, 1_000])

    class Context:
        @staticmethod
        def get_remaining_time_in_millis():
            return next(answers, 1_000)
    out = h.invoke(REMOVE_B, Context())
    assert out["outcome"] == "committed"
    assert w.table_row("t")["location"] != ".vams-catalog/tables/t/aaaaaaaaaaaa/"  # moved
    assert w.table_row("u")["location"] == ".vams-catalog/tables/u/eeeeeeeeeeee/"  # left for the next prune
    assert w.index_keys() == ["/a.csv", "/b.csv"]
    h.clock[0] += 1
    assert h.invoke(REMOVE_B)["outcome"] == "committed"
    assert w.source_keys_in(w.table_row("u")["location"]) == {w.keys.source_key("/a.csv")}
    assert w.index_keys() == ["/a.csv"]


def test_generation_seen_is_advisory_and_logged_never_compared(h):
    w = h.w
    seed_b_archived(w)
    with mock.patch.object(h.prune, "logger") as logger:
        out = h.invoke({**REMOVE_B, "generationSeen": 1})  # stale: the record is at generation 4
    assert out["outcome"] == "committed"
    assert logger.info.call_args.kwargs["generationSeen"] == 1
