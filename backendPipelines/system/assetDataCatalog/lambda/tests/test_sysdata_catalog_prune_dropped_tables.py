#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""A table with no live file is dropped by ``removeFiles`` and its run folders are deleted by ``deleteSuperseded`` after
the same grace as a superseded folder. Moto S3, DynamoDB and SQS, the suite's Glue fake, the real writers' key and row
shapes (``seed_table`` writes the rows and parts the commit writes)."""

import pytest

from sysdata_catalog_prune_world import NOW, ROOT
from test_sysdata_catalog_prune_handler import GRACE, REMOVE_B, h  # noqa: F401 - the fixture

pytestmark = pytest.mark.unit

DELETE_SUPERSEDED = {"operation": "deleteSuperseded", "databaseId": "db1", "assetId": "a1"}
EMPTIED = "aaaaaaaaaaaa"


def dropped(w, table="u", run_key=EMPTIED):
    return w.state.get_item(Key={"databaseId:assetId": "db1:a1", "recordKey": f"DROPPED#{table}#{run_key}"},
                            ConsistentRead=True).get("Item")


def all_dropped(w):
    from boto3.dynamodb.conditions import Key
    return w.state.query(KeyConditionExpression=Key("databaseId:assetId").eq("db1:a1")
                         & Key("recordKey").begins_with("DROPPED#"), ConsistentRead=True)["Items"]


def seed_emptied(w, table="u", parts=("/b.csv",)):
    """``t`` keeps /a.csv; ``table`` holds only the parts of /b.csv, which is archived."""
    w.seed_table("t", ["/a.csv"])
    folder = w.seed_table(table, list(parts), run_key=EMPTIED, file_rows=False)
    for key in parts:
        w.put_file_row(key, state="archived", tables=(table,))
    w.seed_file_index(["/a.csv", *parts])
    return folder


def test_the_last_file_removed_drops_the_table_and_keeps_its_folder_for_the_grace(h):  # noqa: F811
    w = h.w
    folder = seed_emptied(w)
    out = h.invoke(REMOVE_B)
    assert out["outcome"] == "committed"
    assert w.table_row("u") is None and "u" not in w.glue_tables
    assert w.table_row("t") is not None and "t" in w.glue_tables
    record = dropped(w)
    assert record["table"] == "u" and record["location"] == folder and int(record["supersededAt"]) == NOW
    assert len(w.versions(folder)) == 1, "the parts stay until the grace has passed"
    assert w.file_row("/b.csv")["retainedLocations"] == {"u": folder}
    assert w.sync_messages()[-1][0] == {"kind": "deleteSuperseded", "databaseId": "db1", "assetId": "a1",
                                        "notBefore": NOW + GRACE}
    assert w.index_keys() == ["/a.csv"]
    assert w.call_order.index("glue.delete_table") > 0
    # The same prune again finds nothing left to do.
    assert h.invoke(REMOVE_B)["outcome"] in ("noChange", "committed")
    assert len(all_dropped(w)) == 1


def test_the_folder_is_deleted_after_the_grace_and_never_before(h):  # noqa: F811
    w = h.w
    folder = seed_emptied(w)
    h.invoke(REMOVE_B)
    h.clock[0] = NOW + GRACE - 1
    assert h.invoke(DELETE_SUPERSEDED)["outcome"] == "noChange"
    assert len(w.versions(folder)) == 1 and dropped(w) is not None
    h.clock[0] = NOW + GRACE + 1
    assert h.invoke(DELETE_SUPERSEDED)["outcome"] == "committed"
    assert w.versions(folder) == [] and all_dropped(w) == []
    assert h.invoke(DELETE_SUPERSEDED)["outcome"] == "noChange"


def test_a_file_that_returns_before_the_delay_registers_the_table_again_and_keeps_its_new_folder(h):  # noqa: F811
    w = h.w
    folder = seed_emptied(w)
    h.invoke(REMOVE_B)
    # The next run's commit writes a new run folder and the rows for the returning file (what ``seed_table`` writes).
    new = w.seed_table("u", ["/b.csv"], run_key="dddddddddddd")
    h.clock[0] = NOW + GRACE + 1
    assert h.invoke(DELETE_SUPERSEDED)["outcome"] == "committed"
    assert w.versions(folder) == [], "the old folder is garbage once the grace has passed"
    assert len(w.versions(new)) == 1 and w.table_row("u")["location"] == new and all_dropped(w) == []
    # And a prune after the return does not drop the live table.
    assert h.invoke(REMOVE_B)["outcome"] in ("noChange", "committed")
    assert w.table_row("u") is not None and "u" in w.glue_tables


def test_a_file_that_returns_after_the_delay_finds_nothing_to_keep_or_to_delete(h):  # noqa: F811
    w = h.w
    folder = seed_emptied(w)
    h.invoke(REMOVE_B)
    h.clock[0] = NOW + GRACE + 1
    h.invoke(DELETE_SUPERSEDED)
    assert w.versions(folder) == []
    new = w.seed_table("u", ["/b.csv"], run_key="eeeeeeeeeeee")
    assert h.invoke(DELETE_SUPERSEDED)["outcome"] == "noChange"
    assert len(w.versions(new)) == 1


def test_a_folder_a_table_row_names_is_never_deleted_and_its_record_is_removed(h):  # noqa: F811
    w = h.w
    folder = seed_emptied(w)
    h.invoke(REMOVE_B)
    before = len(w.versions(folder))
    w.state.put_item(Item={"databaseId:assetId": "db1:a1", "recordKey": "TABLE#u", "glueTableName": "x",
                           "source": "extract", "location": folder})  # registered over the same folder again
    h.clock[0] = NOW + GRACE + 1
    h.invoke(DELETE_SUPERSEDED)
    assert len(w.versions(folder)) == before and all_dropped(w) == []


def test_two_tables_are_dropped_and_the_table_with_a_live_file_is_kept(h):  # noqa: F811
    w = h.w
    w.seed_table("t", ["/a.csv"])
    first = w.seed_table("u", ["/b.csv"], run_key="aaaaaaaaaaaa", file_rows=False)
    second = w.seed_table("v", ["/b.csv"], run_key="bbbbbbbbbbbb", file_rows=False)
    w.put_file_row("/b.csv", state="archived", tables=("u", "v"))
    w.seed_file_index(["/a.csv", "/b.csv"])
    assert h.invoke(REMOVE_B)["outcome"] == "committed"
    assert w.table_row("u") is None and w.table_row("v") is None and w.table_row("t") is not None
    assert {r["location"] for r in all_dropped(w)} == {first, second}
    assert w.file_row("/b.csv")["retainedLocations"] == {"u": first, "v": second}
    assert set(w.glue_tables) == {"t"}


def test_the_superseded_folders_of_a_dropped_table_follow_it(h):  # noqa: F811
    w = h.w
    folder = seed_emptied(w)
    old = w.seed_superseded("u", [NOW - 100])[0]
    h.invoke(REMOVE_B)
    rows = {r["location"]: int(r["supersededAt"]) for r in all_dropped(w)}
    assert rows == {folder: NOW, old: NOW - 100}
    h.clock[0] = NOW + GRACE + 1
    h.invoke(DELETE_SUPERSEDED)
    assert w.versions(old) == [] and w.versions(folder) == [] and all_dropped(w) == []


def test_an_in_place_table_is_never_dropped_and_owns_no_parts(h):  # noqa: F811
    w = h.w
    w.seed_table("t", ["/a.csv"])
    w.state.put_item(Item={"databaseId:assetId": "db1:a1", "recordKey": "TABLE#v", "glueTableName": "x",
                           "source": "inPlace", "location": "raw/"})
    w.glue_tables["v"] = w.uri("raw/")
    w.put_object(ROOT + "raw/b.csv")
    w.put_file_row("/b.csv", state="archived", tables=("v",))
    w.seed_file_index(["/a.csv", "/b.csv"])
    h.invoke(REMOVE_B)
    assert w.table_row("v") is not None and "v" in w.glue_tables and all_dropped(w) == []
    h.clock[0] = NOW + GRACE + 1
    h.invoke(DELETE_SUPERSEDED)
    assert len(w.versions("raw/")) == 1, "user data is never deleted"


def test_a_table_row_with_a_foreign_location_is_never_dropped_or_deleted(h):  # noqa: F811
    w = h.w
    w.seed_table("t", ["/a.csv"])
    w.state.put_item(Item={"databaseId:assetId": "db1:a1", "recordKey": "TABLE#u", "glueTableName": "x",
                           "source": "extract", "location": ".vams-catalog/tables/other/aaaaaaaaaaaa/"})
    w.glue_tables["u"] = w.uri(".vams-catalog/tables/other/aaaaaaaaaaaa/")
    w.seed_file_index(["/a.csv"])
    h.invoke(REMOVE_B)
    assert w.table_row("u") is not None and all_dropped(w) == []


def test_a_table_a_live_file_names_is_not_dropped_even_with_no_part(h):  # noqa: F811
    w = h.w
    w.seed_table("t", ["/a.csv"])
    w.seed_table("u", [], run_key=EMPTIED, file_rows=False)
    w.put_file_row("/c.csv", state="current", tables=("u",))
    w.put_file_row("/b.csv", state="archived", tables=("t",))
    w.seed_file_index(["/a.csv", "/b.csv"])
    h.invoke(REMOVE_B)
    assert w.table_row("u") is not None and "u" in w.glue_tables and all_dropped(w) == []


def test_a_part_with_no_source_name_keeps_the_table(h):  # noqa: F811
    w = h.w
    folder = seed_emptied(w)
    w.put_object(f"{ROOT}{folder}something-else.parquet")
    h.invoke(REMOVE_B)
    assert w.table_row("u") is not None and all_dropped(w) == []


def test_a_failure_in_the_middle_is_finished_by_the_next_prune_and_nothing_is_deleted_early(h):  # noqa: F811
    w = h.w
    folder = seed_emptied(w)
    original = w.glue.delete_table.side_effect

    def broken(**kwargs):
        raise RuntimeError("Glue is down")

    w.glue.delete_table.side_effect = broken
    with pytest.raises(RuntimeError):
        h.invoke(REMOVE_B)
    # The record of the folder exists, the row and the Glue table are still there.
    assert dropped(w) is not None and w.table_row("u") is not None and "u" in w.glue_tables
    # A cleanup that is due before the drop finished deletes nothing: the row still names the folder.
    h.clock[0] = NOW + GRACE + 1
    h.invoke(DELETE_SUPERSEDED)
    assert len(w.versions(folder)) == 1 and all_dropped(w) == []
    # The next prune plans the drop again, and finishes it.
    w.glue.delete_table.side_effect = original
    h.clock[0] = NOW + GRACE + 10
    assert h.invoke(REMOVE_B)["outcome"] == "committed"
    assert w.table_row("u") is None and "u" not in w.glue_tables and dropped(w) is not None
    assert len(w.versions(folder)) == 1
    h.clock[0] = NOW + 2 * GRACE + 100
    h.invoke(DELETE_SUPERSEDED)
    assert w.versions(folder) == [] and all_dropped(w) == []


def test_a_hostile_dropped_record_is_ignored(h):  # noqa: F811
    w = h.w
    w.seed_table("t", ["/a.csv"])
    w.seed_file_index(["/a.csv"])
    victim = w.seed_run_folder("t", "cccccccccccc")
    for key, table, location in [("DROPPED#t#cccccccccccc", "t", ".vams-catalog/tables/t/cccccccccccc/../../../"),
                                 ("DROPPED#u#aaaaaaaaaaaa", "u", ".vams-catalog/tables/t/cccccccccccc/"),
                                 ("DROPPED#x#bbbbbbbbbbbb", "x", "raw/")]:
        w.state.put_item(Item={"databaseId:assetId": "db1:a1", "recordKey": key, "table": table,
                               "location": location, "supersededAt": NOW - 10_000})
    h.invoke(DELETE_SUPERSEDED)
    assert len(w.versions(victim)) == 1
