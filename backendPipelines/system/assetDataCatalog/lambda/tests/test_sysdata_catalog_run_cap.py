#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The per-run item caps (catalogPlan.cap_run_items): Fargate-routed items first and capped on their own, failed
files after every other file, the rest left for a later run in plan order; and the batch entry point refusing to
start without its module."""

import os
import subprocess

import pytest

from sysdata_catalog_harness import load_local

pytestmark = pytest.mark.unit

MIB = 1024 * 1024
LIMIT = 2048 * MIB


def _plan():
    return load_local("catalogPlan")


def _item(key, size=10, mode="extract", version="v1"):
    return {"relativeFileKey": key, "versionId": version, "size": size, "mode": mode}


def test_failed_files_come_after_files_not_yet_attempted():
    plan = _plan()
    items = [_item(f"/a{n:03d}.csv") for n in range(10)]
    rows = {f"/a{n:03d}.csv": [{"state": plan.STATE_FAILED, "versionId": "v1"}] for n in range(5)}
    chosen, later = plan.cap_run_items(items, rows, 5, 0, None)
    assert [i["relativeFileKey"] for i in chosen] == [f"/a{n:03d}.csv" for n in range(5, 10)]
    assert [i["relativeFileKey"] for i in later] == [f"/a{n:03d}.csv" for n in range(5)]


def test_a_failure_at_another_version_does_not_demote_the_new_version():
    plan = _plan()
    items = [_item("/a.csv", version="v2"), _item("/b.csv")]
    rows = {"/a.csv": [{"state": plan.STATE_FAILED, "versionId": "v1"}]}
    chosen, _ = plan.cap_run_items(items, rows, 1, 0, None)
    assert [i["relativeFileKey"] for i in chosen] == ["/a.csv"]


def test_failed_files_still_run_when_there_is_room():
    plan = _plan()
    items = [_item("/a.csv"), _item("/b.csv")]
    rows = {"/a.csv": [{"state": plan.STATE_FAILED, "versionId": "v1"}]}
    chosen, later = plan.cap_run_items(items, rows, 5, 0, None)
    assert [i["relativeFileKey"] for i in chosen] == ["/b.csv", "/a.csv"] and later == []


def test_fargate_routed_items_run_first_and_have_their_own_cap():
    plan = _plan()
    large = [_item(f"/big{n}.parquet", size=LIMIT + 1) for n in range(4)]
    small = [_item(f"/s{n}.csv") for n in range(6)]
    in_place = [_item("/table/x.parquet", size=LIMIT + 1, mode="inPlaceCheck")]
    chosen, later = plan.cap_run_items(small[:3] + large + small[3:] + in_place, {}, 5, 2, LIMIT)
    keys = [i["relativeFileKey"] for i in chosen]
    # Two Fargate-routed extract items first, then five others (an in-place check never goes to Fargate).
    assert keys == ["/big0.parquet", "/big1.parquet", "/s0.csv", "/s1.csv", "/s2.csv", "/s3.csv", "/s4.csv"]
    assert [i["relativeFileKey"] for i in later] == ["/big2.parquet", "/big3.parquet", "/s5.csv",
                                                     "/table/x.parquet"]
    assert [i["plannedRoute"] for i in chosen] == ["fargate"] * 2 + ["lambda"] * 5
    assert all("plannedRoute" not in i for i in later)


def test_without_the_extractor_large_files_count_as_lambda_items():
    plan = _plan()
    items = [_item("/big.parquet", size=LIMIT + 1), _item("/s.csv")]
    chosen, later = plan.cap_run_items(items, {}, 1, 0, None)
    assert [i["relativeFileKey"] for i in chosen] == ["/big.parquet"]
    assert [i["relativeFileKey"] for i in later] == ["/s.csv"]
    assert [i["plannedRoute"] for i in chosen] == ["lambda"]



# ---------------------------------------------------------------------------------------------------------------
# Carry-forward duties of Tasks 37 and 39 (P9a review round 2, R2-M1), simulated over successive runs: the plan and
# the cap are real, the commit is the row each duty requires. When the commit lands, its own tests replace these.
# ---------------------------------------------------------------------------------------------------------------

SCHEMA_HASH = "h" * 64
DOCUMENT = {"schemaVersion": 1, "tables": [{"name": "t", "source": "extract", "format": "csv", "location": "",
                                            "match": ["*.csv"], "columns": [{"name": "x", "type": "bigint"}]}]}


class _NoLookup:
    def content_identity(self, key, version):
        return None

    def source_stamp(self, key, version):
        return None

    def source_row(self, database_id, asset_id, key, version):
        return None

    def part_locations(self, source_row, stamp):
        return None


def _run(plan, files, rows, reason, cap):
    built = plan.build_plan(files, DOCUMENT, SCHEMA_HASH, rows, reason, None, _NoLookup(),
                            context={"databaseId": "db", "assetId": "a"})
    chosen, _ = plan.cap_run_items(built.items, rows, cap, 0, None)
    return [i["relativeFileKey"] for i in chosen]


def _commit(rows, keys, state):
    for key in keys:
        rows[key] = [{"relativeFileKey": key, "versionId": "v1", "schemaHash": SCHEMA_HASH, "state": state}]


def _files(plan, count):
    return [plan.PlanFile(f"/f{n:02d}.csv", "v1", 10, None, "e") for n in range(count)]


def test_a_follow_up_run_that_is_not_forced_advances_past_the_planned_files():
    """R2-M1 (b): with a current row per committed file, each non-forced follow-up plans only files not yet run."""
    plan = _plan()
    files, rows, seen = _files(plan, 7), {}, []
    for _ in range(4):
        keys = _run(plan, files, rows, "coalesced", 3)
        if not keys:
            break
        seen.extend(keys)
        _commit(rows, keys, "current")
    assert seen == [f.relative_key for f in files]


def test_a_reprocess_follow_up_would_plan_the_same_files_again():
    """R2-M1 (b), the reason the follow-up must not use ``reprocess``: a forced plan ignores the rows, so the capped
    run takes the same head of the list every time and the tail is never reached."""
    plan = _plan()
    files, rows = _files(plan, 7), {}
    first = _run(plan, files, rows, "reprocess", 3)
    _commit(rows, first, "current")
    assert _run(plan, files, rows, "reprocess", 3) == first


def test_files_that_keep_failing_do_not_starve_the_rest():
    """R2-M1 (a): a file whose extraction failed has a ``failed`` row at its version, so the next runs plan the
    files not yet attempted before it. Without that row the same failing head would fill every run."""
    plan = _plan()
    files, rows, done = _files(plan, 6), {}, []
    failing = {"/f00.csv", "/f01.csv"}
    for _ in range(4):
        keys = _run(plan, files, rows, "coalesced", 2)
        _commit(rows, [k for k in keys if k in failing], plan.STATE_FAILED)
        _commit(rows, [k for k in keys if k not in failing], "current")
        done.extend(k for k in keys if k not in failing)
    assert done == ["/f02.csv", "/f03.csv", "/f04.csv", "/f05.csv"]
    # Control: with no row for a failure, the failing files hold the head of every run.
    rows = {}
    for _ in range(3):
        keys = _run(plan, files, rows, "coalesced", 2)
        _commit(rows, [k for k in keys if k not in failing], "current")
    assert keys == ["/f00.csv", "/f01.csv"]

def test_the_batch_entry_point_refuses_without_its_module(tmp_path):
    script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "catalogEntrypoint.sh")
    text = open(script, encoding="utf-8").read()
    assert "fargateExtract.py" in text and "useFargateExtractor" in text
    # Run the batch branch with /var/task replaced by an empty directory.
    patched = tmp_path / "entry.sh"
    patched.write_text(text.replace("/var/task", str(tmp_path / "task")))
    (tmp_path / "task").mkdir()
    result = subprocess.run(["sh", str(patched)], env={"CATALOG_RUN_MODE": "batch", "PATH": os.environ["PATH"]},
                            capture_output=True, text=True, check=False)
    assert result.returncode == 64
    assert "useFargateExtractor" in result.stderr
