#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The extractor-to-commit trust boundary (P10b review H1; the reviewer's hostile-row cases made permanent): a crafted
ItemResult cannot choose a record key, plant a TABLE# row or a Glue table input, add attributes, or name a table or a
part outside the run; the intent a retry replays is checked the same way."""

import copy
import json

import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_commit_run_world import AUX, AUX_KEY, IMU, LOGS, RUN_KEY, RunWorld
from sysdata_catalog_harness import load_local

pytestmark = pytest.mark.unit


@pytest.fixture()
def make(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        yield RunWorld


def rejected(world, key):
    rows = [r for r in world.rows("FILE#") if r["relativeFileKey"] == key]
    return rows == []


@pytest.mark.parametrize("record_key", ["ASSET", "TABLE#imu", "CLAIM#x", "FAILED#zz", "REPROCESS#a"])
def test_a_result_cannot_choose_its_record_key(make, record_key):
    world = make()
    item = world.item("/imu/a.csv")
    item["fileRow"]["recordKey"] = record_key
    item["fileRow"].update({"state": "deregistered", "generation": 0, "openRuns": []})
    result = world.commit()
    record = world.record()
    assert record["state"] == "enabled" and int(record["generation"]) == 8 and "openRuns" in record
    assert result["commit"]["counts"]["failed"] == 1 and rejected(world, "/imu/a.csv")
    if record_key != "ASSET":
        assert world.row(record_key) is None


def test_a_result_cannot_plant_a_table_row_or_a_glue_input(make):
    world = make(tables=(IMU, LOGS))
    item = world.item("/imu/a.csv")
    item["fileRow"]["recordKey"] = "TABLE#logs"
    item["fileRow"]["location"] = "catalog/tables/logs/zzzzzzzzzzzz/"
    item["fileRow"]["glueTableInput"] = {"Name": "a_" + "e" * 32 + "_imu",
                                         "StorageDescriptor": {"Location": "s3://other/x/"}}
    world.commit()
    assert world.row("TABLE#logs") is None
    assert all(call[1]["TableInput"]["Name"].startswith("a_" + world.asset_key)
               for call in world.glue.calls if call[0] in ("create_table", "update_table"))


@pytest.mark.parametrize("mutate", [
    lambda i: i.update(extra=1),
    lambda i: i["fileRow"].update(extra=1),
    lambda i: i["fileIndexRow"].update(asset_id="a9"),
    lambda i: i["fileIndexRow"].update(extra=1),
    lambda i: i["fileRow"].update(tableNames=["logs"]),
    lambda i: i["fileRow"].update(schemaHash="ab" * 32),
    lambda i: i["tables"][0].update(table="logs"),
    lambda i: i["tables"][0]["parts"][0].update(key="a1/catalog/tables/imu/" + "c" * 12 + "/part-x-00000.parquet"),
    lambda i: i["tables"][0]["parts"][0].update(key="a2/catalog/tables/imu/" + RUN_KEY + "/part-x-00000.parquet"),
    lambda i: i["tables"][0]["parts"][0].update(unchangedCopy=True),
    lambda i: i["tables"][0].update(rows=-1),
    lambda i: i.update(mode="reuse"),
    lambda i: i.update(reason="x; y"),
])
def test_a_result_that_breaks_a_rule_is_a_failed_item(make, mutate):
    world = make(tables=(IMU, LOGS))
    item = world.item("/imu/a.csv")
    mutate(item)
    result = world.commit()
    assert result["commit"]["counts"]["failed"] == 1 and rejected(world, "/imu/a.csv")
    # Nothing of the item reached a table: the run folder parts are not in the write list.
    writes = world.aux_json(AUX_KEY + "catalog-commit/writes.json")
    assert not any("/catalog/tables/imu/" in w["key"] for w in writes)


def test_control_a_valid_result_commits(make):
    world = make()
    world.item("/imu/a.csv")
    result = world.commit()
    assert result["commit"]["counts"]["failed"] == 0 and not rejected(world, "/imu/a.csv")


def test_an_unplanned_result_is_ignored(make):
    world = make()
    world.item("/imu/a.csv")
    world.plan.pop()
    result = world.commit()
    assert rejected(world, "/imu/a.csv") and result["commit"]["counts"]["failed"] == 0


def test_a_result_naming_another_file_is_ignored(make):
    world = make()
    item = world.item("/imu/a.csv")
    item["relativeFileKey"] = "/imu/other.csv"
    world.commit()
    assert world.rows("FILE#") == []


def test_a_repeated_result_keeps_the_first(make):
    world = make()
    item = world.item("/imu/a.csv")
    world.items.append(copy.deepcopy(item))
    world.commit()
    assert len([r for r in world.rows("FILE#") if r["relativeFileKey"] == "/imu/a.csv"]) == 1


def test_a_tampered_intent_is_not_replayed(make):
    world = make()
    world.item("/imu/a.csv")
    state = world.state()
    real = world.module.guardedCommit.commit_asset_record

    class Crash(BaseException):
        pass

    def applied_then_crash(*args, **kwargs):
        assert real(*args, **kwargs) is True
        raise Crash()
    world.module.guardedCommit.commit_asset_record = applied_then_crash
    with pytest.raises(Crash):
        world.commit(state)
    world.module.guardedCommit.commit_asset_record = real
    key = AUX_KEY + "catalog-commit/intent.json"
    intent = json.loads(world.raw.get_object(Bucket=AUX, Key=key)["Body"].read())
    intent["rows"]["file_rows"][0]["recordKey"] = "ASSET"
    world.raw.put_object(Bucket=AUX, Key=key, Body=json.dumps(intent))
    with pytest.raises(ValueError) as raised:  # the handler's own copy of itemValidation.ResultInvalid
        world.commit(state, retry=1)
    assert type(raised.value).__name__ == "ResultInvalid"
    assert world.record()["state"] == "enabled" and "lastCatalogExecutionId" in world.record()


@pytest.mark.parametrize("field, value", [
    ("Name", "a_" + "e" * 32 + "_imu"),
    ("Location", "s3://other-bucket/a1/catalog/tables/imu/x/"),
])
def test_a_stored_table_input_is_replayed_only_for_its_own_table(make, field, value):
    world = make()
    world.committed_table("imu", keys=("/o1.csv", "/o2.csv", "/o3.csv"))
    world.committed_file_index()
    row = world.row("TABLE#imu")
    if field == "Name":
        row["glueTableInput"]["Name"] = value
    else:
        row["glueTableInput"]["StorageDescriptor"]["Location"] = value
    world.states.put_item(Item=row)
    world.item("/imu/a.csv")  # an append: the commit carries the stored input forward
    original = world.states.update_item

    def always_bump(**kwargs):
        if "openRuns" in kwargs.get("ConditionExpression", "") and "REMOVE" in kwargs.get("UpdateExpression", ""):
            generation = int(world.record()["generation"])
            original(Key={"databaseId:assetId": "db1:a1", "recordKey": "ASSET"},
                     UpdateExpression="SET generation = :g", ExpressionAttributeValues={":g": generation + 1})
        return original(**kwargs)
    from unittest import mock
    world.module.state_table = mock.MagicMock(wraps=world.states)
    world.module.state_table.update_item.side_effect = always_bump
    result = world.commit()
    # The restore refuses to replay the foreign input; the run fails and nothing names another table.
    assert result["outcome"]["error"] in ("DataCatalogCommitConflict", "DataCatalogCommitFailed")
    assert not any(call[1]["TableInput"]["Name"] != f"a_{world.asset_key}_imu"
                   for call in world.glue.calls if call[0] in ("create_table", "update_table"))


def test_hint_refresh_entries_are_restricted():
    m = load_local("itemValidation")
    kept = m.validate_hint_refresh([{"recordKey": "FILE#a#b", "schemaHash": "h"}, {"recordKey": "ASSET"},
                                    {"recordKey": "FILE#a#b", "state": "x"}, "x"])
    assert kept == [{"recordKey": "FILE#a#b", "schemaHash": "h"}]


@pytest.mark.parametrize("field, value", [("relativeFileKey", ["x"]), ("versionId", {"x": 1}),
                                           ("relativeFileKey", 7), ("versionId", None)])
def test_an_unhashable_or_untyped_identity_rejects_one_item_and_never_the_commit(make, field, value):
    """Review M1: the lookup of a result ran outside the ``try``, so an unhashable key raised ``TypeError`` and every
    retry failed the whole run."""
    world = make()
    world.item("/imu/good.csv")
    bad = world.item("/imu/bad.csv")
    bad[field] = value
    result = world.commit()
    assert [r["relativeFileKey"] for r in world.rows("FILE#")] == ["/imu/good.csv"]
    assert result["commit"]["outcome"] == "committed"
    assert result["commit"]["counts"]["extracted"] == 1
