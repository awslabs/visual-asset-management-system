# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""The v2.6 to v2.7 upgrade step ``fileVersionHistoryBackfill`` against a versioned bucket and the tables (#2151).

The step (infra/deploymentDataMigration/v2.6_to_v2.7/upgrade/file_version_history_backfill.py) writes the file
version history rows the file routes read, so it is tested from the backend's side, as the other migration steps
whose result the backend reads are (test_permanent_delete_moved_file_versions.py): the migration tree carries no
committed tests (infra Development Rule 6). The step module is loaded by path, with its sibling module
``asset_location_file_to_folder`` registered for the load only.

-   A dry run counts the rows it would write and writes none; a real run writes each missing row, a version's from
    its own metadata (``direct`` without a ``vams-changesource``) and a marker's as ``direct``, never over a row,
    and changes no object; a second run writes none. A run creates its output folder when it does not exist.
-   A move or rename made before 2.7.0 left a row-less marker at the source: the marker right after the version a
    ``fileMove`` / ``fileRename`` copy names gets that change source and the copying user; every other
    marker stays ``direct``; a source key whose history cannot be read keeps its markers unrecorded.
-   A version whose HeadObject is refused counts as an error and the step exits 1, so a re-run records it.
-   ``--resume`` continues after the last asset processed and appends to the run's report, so each asset is reported
    once and the counts are the whole scan's; a ``--limit`` run that stops before the scan's end says so, also when
    it failed too. A run stopped between an asset's checkpoint and its report line, or while writing
    the line, or before the checkpoint, still reports each asset once and the report agrees with the counts.
-   The ``null`` version (written before the bucket had versioning) is read by that id, so a later version or a
    delete marker that is current does not stand in for it.
-   The runner refuses a ``--limit`` below 1, and a config file ``limit`` below 1.
"""

import importlib.util
import json
import os
import pathlib
import subprocess
import sys
from unittest.mock import patch

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

REPO_ROOT = pathlib.Path(__file__).resolve().parents[4]
UPGRADE_DIR = REPO_ROOT / "infra" / "deploymentDataMigration" / "v2.6_to_v2.7" / "upgrade"


def _load(name, path, dependencies=None):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, dependencies or {}):
        spec.loader.exec_module(module)
    return module


FILE_TO_FOLDER = _load("asset_location_file_to_folder_for_backfill_tests",
                       UPGRADE_DIR / "asset_location_file_to_folder.py")
HB = _load("file_version_history_backfill_for_tests", UPGRADE_DIR / "file_version_history_backfill.py",
           {"asset_location_file_to_folder": FILE_TO_FOLDER})

REGION = "us-east-1"
BUCKET = "assets-bucket"
CFG = {"asset_storage_table_name": "assets", "s3_asset_buckets_storage_table_name": "buckets",
       "asset_file_version_history_storage_table_name": "history"}
CHECKPOINT = "fileVersionHistoryBackfill-{mode}-checkpoint.json"


def _tables(ddb):
    ddb.create_table(TableName="assets", BillingMode="PAY_PER_REQUEST",
                     AttributeDefinitions=[{"AttributeName": "databaseId", "AttributeType": "S"},
                                           {"AttributeName": "assetId", "AttributeType": "S"}],
                     KeySchema=[{"AttributeName": "databaseId", "KeyType": "HASH"},
                                {"AttributeName": "assetId", "KeyType": "RANGE"}])
    ddb.create_table(TableName="buckets", BillingMode="PAY_PER_REQUEST",
                     AttributeDefinitions=[{"AttributeName": "bucketId", "AttributeType": "S"}],
                     KeySchema=[{"AttributeName": "bucketId", "KeyType": "HASH"}])
    ddb.create_table(TableName="history", BillingMode="PAY_PER_REQUEST",
                     AttributeDefinitions=[{"AttributeName": "databaseId:assetId:filePath", "AttributeType": "S"},
                                           {"AttributeName": "versionId", "AttributeType": "S"},
                                           {"AttributeName": "databaseId:assetId", "AttributeType": "S"}],
                     KeySchema=[{"AttributeName": "databaseId:assetId:filePath", "KeyType": "HASH"},
                                {"AttributeName": "versionId", "KeyType": "RANGE"}],
                     GlobalSecondaryIndexes=[{"IndexName": "DatabaseIdAssetIdIndex",
                                              "KeySchema": [{"AttributeName": "databaseId:assetId", "KeyType": "HASH"},
                                                            {"AttributeName": "versionId", "KeyType": "RANGE"}],
                                              "Projection": {"ProjectionType": "ALL"}}])


def _asset(ddb, database_id, asset_id, location):
    ddb.put_item(TableName="assets", Item={"databaseId": {"S": database_id}, "assetId": {"S": asset_id},
                                           "bucketId": {"S": "b1"}, "assetLocation": {"M": {"Key": {"S": location}}}})


@pytest.fixture
def world(tmp_path):
    with mock_aws():
        ddb = boto3.client("dynamodb", region_name=REGION)
        s3 = boto3.client("s3", region_name=REGION)
        _tables(ddb)
        ddb.put_item(TableName="buckets", Item={"bucketId": {"S": "b1"}, "bucketName": {"S": BUCKET},
                                                "baseAssetsPrefix": {"S": "/"}})
        s3.create_bucket(Bucket=BUCKET)
        s3.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        v = {}
        # a1: a file with three versions (direct, a VAMS upload, direct), a direct delete marker on another file,
        # a file in a folder named like a system folder (asset data, #650), a folder marker, and the nested asset a2 at a1/inner/
        v["v1"] = s3.put_object(Bucket=BUCKET, Key="a1/model.glb", Body=b"1")["VersionId"]
        v["v2"] = s3.put_object(Bucket=BUCKET, Key="a1/model.glb", Body=b"2", Metadata={
            "vams-changesource": "upload", "vams-changeuserid": "alice"})["VersionId"]
        v["v3"] = s3.put_object(Bucket=BUCKET, Key="a1/model.glb", Body=b"3")["VersionId"]
        v["g1"] = s3.put_object(Bucket=BUCKET, Key="a1/gone.bin", Body=b"g")["VersionId"]
        v["gm"] = s3.delete_object(Bucket=BUCKET, Key="a1/gone.bin")["VersionId"]
        s3.put_object(Bucket=BUCKET, Key="a1/preview/x.png", Body=b"p")
        s3.put_object(Bucket=BUCKET, Key="a1/sub/", Body=b"")
        v["n1"] = s3.put_object(Bucket=BUCKET, Key="a1/inner/n.obj", Body=b"n", Metadata={
            "vams-changesource": "workflowExecution", "vams-changeworkflowexecutionid": "ex1"})["VersionId"]
        _asset(ddb, "db1", "a1", "a1/")
        _asset(ddb, "db1", "a2", "a1/inner/")
        # v3 already has bucket sync's row
        ddb.put_item(TableName="history", Item={
            "databaseId:assetId:filePath": {"S": "db1:a1:/model.glb"}, "versionId": {"S": v["v3"]},
            "databaseId:assetId": {"S": "db1:a1"}, "filePath": {"S": "/model.glb"}, "changeSource": {"S": "direct"},
            "resolvedBy": {"S": "fastPath"}})
        yield ddb, s3, v, {**CFG, "output_dir": str(tmp_path)}, tmp_path


def _rows(ddb):
    items = ddb.scan(TableName="history")["Items"]
    return {(i["filePath"]["S"], i["versionId"]["S"]): {k: list(val.values())[0] for k, val in i.items()}
            for i in items}


def _report_lines(tmp_path):
    reports = [name for name in os.listdir(tmp_path) if name.endswith(".jsonl")]
    return reports, [json.loads(line) for name in reports for line in open(tmp_path / name)]


def _object_versions(s3):
    listed = s3.list_object_versions(Bucket=BUCKET)
    return ({(e["Key"], e["VersionId"]) for e in listed.get("Versions", [])},
            {(e["Key"], e["VersionId"]) for e in listed.get("DeleteMarkers", [])})


@pytest.mark.unit
class TestDryRealAndSecondRun:
    def test_a_dry_run_counts_and_writes_nothing(self, world):
        ddb, s3, _, cfg, _ = world
        counts = HB.run_backfill(ddb, s3, cfg, dry_run=True)
        assert counts["would-write"] == 6  # v1, v2, g1, gm, preview/x.png for a1; n1 for a2
        assert (counts["already-recorded"], counts["written"], counts["errors"]) == (1, 0, 0)
        assert counts["held-by-another-asset"] == 1  # a1's listing sees a2's n.obj
        assert set(_rows(ddb)) == {("/model.glb", world[2]["v3"])}

    def test_a_real_run_writes_each_missing_row_and_changes_no_object(self, world):
        ddb, s3, v, cfg, _ = world
        before = _object_versions(s3)
        counts = HB.run_backfill(ddb, s3, cfg, dry_run=False)
        assert (counts["written"], counts["errors"]) == (6, 0)
        rows = _rows(ddb)
        assert rows[("/model.glb", v["v1"])]["changeSource"] == "direct"
        assert (rows[("/model.glb", v["v2"])]["changeSource"], rows[("/model.glb", v["v2"])]["changeUserId"]) == (
            "upload", "alice")
        assert rows[("/model.glb", v["v3"])]["resolvedBy"] == "fastPath"  # the existing row is kept
        assert rows[("/gone.bin", v["gm"])]["changeSource"] == "direct"
        nested = rows[("/n.obj", v["n1"])]
        assert (nested["databaseId:assetId"], nested["changeSource"], nested["changeWorkflowExecutionId"]) == (
            "db1:a2", "workflowExecution", "ex1")
        assert {r["resolvedBy"] for r in rows.values()} <= {"upgradeBackfill", "fastPath"}
        assert any(path == "/preview/x.png" for path, _ in rows)  # a reserved name below the asset folder is asset data
        assert not any(path.endswith("/") for path, _ in rows)
        assert _object_versions(s3) == before

    @pytest.mark.parametrize("dry_run", [True, False])
    def test_a_run_creates_its_output_folder(self, world, dry_run):
        ddb, s3, _, cfg, tmp_path = world
        output_dir = tmp_path / "not-created-yet" / "history"
        counts = HB.run_backfill(ddb, s3, {**cfg, "output_dir": str(output_dir)}, dry_run=dry_run)
        assert counts["errors"] == 0
        reports = [name for name in os.listdir(output_dir) if name.endswith(".jsonl")]
        assert len(reports) == 1  # the run's report, in the folder it created
        assert len([json.loads(line) for line in open(output_dir / reports[0])]) == counts["assets-scanned"]

    def test_a_second_run_writes_nothing(self, world):
        ddb, s3, _, cfg, _ = world
        HB.run_backfill(ddb, s3, cfg, dry_run=False)
        again = HB.run_backfill(ddb, s3, cfg, dry_run=False)
        assert (again["written"], again["would-write"], again["already-recorded"]) == (0, 0, 7)

    def test_a_row_written_meanwhile_is_never_replaced(self, world, monkeypatch):
        ddb, s3, v, cfg, _ = world
        monkeypatch.setattr(HB, "recorded_versions", lambda *a, **kw: {})  # the read missed every row
        counts = HB.run_backfill(ddb, s3, cfg, dry_run=False)
        assert counts["already-recorded"] == 1  # v3, refused by the condition
        assert _rows(ddb)[("/model.glb", v["v3"])]["resolvedBy"] == "fastPath"

    def test_an_archived_asset_is_recorded_under_its_live_database_id(self, world):
        ddb, s3, _, cfg, _ = world
        version = s3.put_object(Bucket=BUCKET, Key="old/f.txt", Body=b"o")["VersionId"]
        _asset(ddb, "db1#deleted", "old", "old/")
        HB.run_backfill(ddb, s3, cfg, dry_run=False)
        assert _rows(ddb)[("/f.txt", version)]["databaseId:assetId"] == "db1:old"


@pytest.mark.unit
class TestReadFailures:
    def test_a_refused_head_object_is_an_error_and_a_re_run_records_it(self, world):
        ddb, s3, v, cfg, _ = world
        real_head = s3.head_object

        def _refuse_v1(**kwargs):
            if kwargs.get("VersionId") == v["v1"]:
                raise ClientError({"Error": {"Code": "AccessDenied", "Message": "denied"}}, "HeadObject")
            return real_head(**kwargs)

        with patch.object(s3, "head_object", side_effect=_refuse_v1):
            counts = HB.run_backfill(ddb, s3, cfg, dry_run=False)
        assert (counts["errors"], counts["written"]) == (1, 5)
        assert HB.exit_status(counts) == 1 and HB.outcome(counts).startswith("failed")
        assert ("/model.glb", v["v1"]) not in _rows(ddb)

        again = HB.run_backfill(ddb, s3, cfg, dry_run=False)
        assert (again["written"], again["errors"]) == (1, 0)
        assert _rows(ddb)[("/model.glb", v["v1"])]["changeSource"] == "direct"

    def test_an_asset_whose_bucket_cannot_be_read_is_reported_and_the_run_goes_on(self, world):
        ddb, s3, _, cfg, tmp_path = world
        ddb.put_item(TableName="buckets", Item={"bucketId": {"S": "b2"}, "bucketName": {"S": "no-such-bucket"},
                                                "baseAssetsPrefix": {"S": "/"}})
        ddb.put_item(TableName="assets", Item={"databaseId": {"S": "db2"}, "assetId": {"S": "z1"},
                                               "bucketId": {"S": "b2"},
                                               "assetLocation": {"M": {"Key": {"S": "z1/"}}}})
        counts = HB.run_backfill(ddb, s3, cfg, dry_run=False)
        assert (counts["errors"], counts["written"]) == (1, 6)
        _, lines = _report_lines(tmp_path)
        z1 = [line for line in lines if line["assetId"] == "z1"]
        assert [(line["outcome"], line["error"]) for line in z1] == [("errors", "NoSuchBucket")]


LEGACY_BUCKET = "legacy-bucket"


def _null_versions(ddb, s3):
    """An asset in a bucket that had no versioning when its two files were written, so each file's first version is
    the null version; then versioning is on, one file gets a VAMS upload and the other is deleted straight in S3."""
    s3.create_bucket(Bucket=LEGACY_BUCKET)
    s3.put_object(Bucket=LEGACY_BUCKET, Key="old/over.glb", Body=b"1")
    s3.put_object(Bucket=LEGACY_BUCKET, Key="old/del.glb", Body=b"1")
    s3.put_bucket_versioning(Bucket=LEGACY_BUCKET, VersioningConfiguration={"Status": "Enabled"})
    upload = s3.put_object(Bucket=LEGACY_BUCKET, Key="old/over.glb", Body=b"2", Metadata={
        "vams-changesource": "upload", "vams-changeuserid": "alice"})["VersionId"]
    marker = s3.delete_object(Bucket=LEGACY_BUCKET, Key="old/del.glb")["VersionId"]
    ddb.put_item(TableName="buckets", Item={"bucketId": {"S": "b-legacy"}, "bucketName": {"S": LEGACY_BUCKET},
                                            "baseAssetsPrefix": {"S": "/"}})
    ddb.put_item(TableName="assets", Item={"databaseId": {"S": "db1"}, "assetId": {"S": "old"},
                                           "bucketId": {"S": "b-legacy"},
                                           "assetLocation": {"M": {"Key": {"S": "old/"}}}})
    return upload, marker


@pytest.mark.unit
class TestTheNullVersionIsReadByItsId:
    """A read without a version id gets the key's current version, not the null version."""

    def test_a_null_version_a_later_upload_overwrote_is_direct(self, world):
        ddb, s3, _, cfg, _ = world
        upload, _ = _null_versions(ddb, s3)
        counts = HB.run_backfill(ddb, s3, cfg, dry_run=False)
        rows = _rows(ddb)
        assert rows[("/over.glb", "null")]["changeSource"] == "direct"
        assert "changeUserId" not in rows[("/over.glb", "null")]
        assert (rows[("/over.glb", upload)]["changeSource"], rows[("/over.glb", upload)]["changeUserId"]) == (
            "upload", "alice")
        assert counts["errors"] == 0

    def test_a_null_version_behind_a_delete_marker_is_recorded_not_gone(self, world):
        ddb, s3, _, cfg, _ = world
        _, marker = _null_versions(ddb, s3)
        counts = HB.run_backfill(ddb, s3, cfg, dry_run=False)
        rows = _rows(ddb)
        assert rows[("/del.glb", "null")]["changeSource"] == "direct"
        assert rows[("/del.glb", marker)]["changeSource"] == "direct"
        assert (counts["gone"], counts["errors"]) == (0, 0)


def _move_metadata(source, path_from, version_from, user):
    return {"vams-changesource": source, "vams-changeuserid": user, "vams-changeassetidfrom": "a1",
            "vams-changedatabaseidfrom": "db1", "vams-changeassetfilepathfrom": path_from,
            "vams-changeassetfileversionfrom": version_from}


def _seed_moves(ddb, s3):
    """Shapes a release before 2.7.0 left: VAMS copied the source with move metadata, then deleted it (a marker,
    no row)."""
    v = {}
    # A move whose copy bucket sync recorded (its row names the source)
    v["b1"] = s3.put_object(Bucket=BUCKET, Key="a1/b.glb", Body=b"b")["VersionId"]
    v["mv"] = s3.put_object(Bucket=BUCKET, Key="a1/moved/b.glb", Body=b"b",
                            Metadata=_move_metadata("fileMove", "/b.glb", v["b1"], "alice"))["VersionId"]
    v["bm"] = s3.delete_object(Bucket=BUCKET, Key="a1/b.glb")["VersionId"]
    ddb.put_item(TableName="history", Item={
        "databaseId:assetId:filePath": {"S": "db1:a1:/moved/b.glb"}, "versionId": {"S": v["mv"]},
        "databaseId:assetId": {"S": "db1:a1"}, "filePath": {"S": "/moved/b.glb"},
        "changeSource": {"S": "fileMove"}, "changeUserId": {"S": "alice"}, "changeAssetIdFrom": {"S": "a1"},
        "changeDatabaseIdFrom": {"S": "db1"}, "changeAssetFilePathFrom": {"S": "/b.glb"},
        "changeAssetFileVersionFrom": {"S": v["b1"]}})
    # A rename whose copy has no row (read from its metadata)
    v["c1"] = s3.put_object(Bucket=BUCKET, Key="a1/c.glb", Body=b"c",
                            Metadata={"vams-changesource": "upload", "vams-changeuserid": "bob"})["VersionId"]
    s3.put_object(Bucket=BUCKET, Key="a1/c2.glb", Body=b"c",
                  Metadata=_move_metadata("fileRename", "/c.glb", v["c1"], "bob"))
    v["cm"] = s3.delete_object(Bucket=BUCKET, Key="a1/c.glb")["VersionId"]
    # A copy of d.glb, then a delete straight in Amazon S3: a copy is not a move
    v["d1"] = s3.put_object(Bucket=BUCKET, Key="a1/d.glb", Body=b"d")["VersionId"]
    s3.put_object(Bucket=BUCKET, Key="a1/d-copy.glb", Body=b"d",
                  Metadata=_move_metadata("fileCopy", "/d.glb", v["d1"], "carol"))
    v["dm"] = s3.delete_object(Bucket=BUCKET, Key="a1/d.glb")["VersionId"]
    # A copy naming e.glb v1 as a move source, but the marker follows a later version
    v["e1"] = s3.put_object(Bucket=BUCKET, Key="a1/e.glb", Body=b"e")["VersionId"]
    s3.put_object(Bucket=BUCKET, Key="a1/e-moved.glb", Body=b"e",
                  Metadata=_move_metadata("fileMove", "/e.glb", v["e1"], "dave"))
    s3.put_object(Bucket=BUCKET, Key="a1/e.glb", Body=b"e2")
    v["em"] = s3.delete_object(Bucket=BUCKET, Key="a1/e.glb")["VersionId"]
    return v


@pytest.mark.unit
class TestMoveAndRenameMarkers:
    def test_the_source_marker_gets_the_move_and_the_copying_user(self, world):
        ddb, s3, _, cfg, _ = world
        v = _seed_moves(ddb, s3)
        counts = HB.run_backfill(ddb, s3, cfg, dry_run=False)
        rows = _rows(ddb)
        moved, renamed = rows[("/b.glb", v["bm"])], rows[("/c.glb", v["cm"])]
        assert (moved["changeSource"], moved["changeUserId"], moved["resolvedBy"]) == (
            "fileMove", "alice", "upgradeBackfill")
        assert (renamed["changeSource"], renamed["changeUserId"], renamed["resolvedBy"]) == (
            "fileRename", "bob", "upgradeBackfill")
        assert (counts["moves-attributed"], counts["errors"]) == (2, 0)

    def test_every_other_marker_stays_direct(self, world):
        ddb, s3, base, cfg, _ = world
        v = _seed_moves(ddb, s3)
        HB.run_backfill(ddb, s3, cfg, dry_run=False)
        rows = _rows(ddb)
        assert rows[("/gone.bin", base["gm"])]["changeSource"] == "direct"  # an unrelated direct delete
        assert rows[("/d.glb", v["dm"])]["changeSource"] == "direct"  # after a copy, not a move
        assert rows[("/e.glb", v["em"])]["changeSource"] == "direct"  # not right after the named version
        assert "changeUserId" not in rows[("/d.glb", v["dm"])]

    def test_a_source_key_whose_history_cannot_be_read_keeps_its_markers_unrecorded(self, world, monkeypatch):
        ddb, s3, _, cfg, _ = world
        v = _seed_moves(ddb, s3)

        def _unreadable(client, bucket, key):
            raise ClientError({"Error": {"Code": "SlowDown", "Message": "x"}}, "ListObjectVersions")

        monkeypatch.setattr(HB.file_to_folder, "exact_versions", _unreadable)
        counts = HB.run_backfill(ddb, s3, cfg, dry_run=False)
        rows = _rows(ddb)
        # b.glb, c.glb and e.glb are named as move sources, so each one's history is needed
        assert {("/b.glb", v["bm"]), ("/c.glb", v["cm"]), ("/e.glb", v["em"])}.isdisjoint(rows)
        assert counts["errors"] == 3
        assert rows[("/d.glb", v["dm"])]["changeSource"] == "direct"  # no move names d.glb


def _more_assets(ddb, s3, count):
    """`count` more assets of one direct file each, so the scan has several pages."""
    for index in range(count):
        asset_id = f"x{index:02d}"
        s3.put_object(Bucket=BUCKET, Key=f"{asset_id}/f.bin", Body=b"x")
        _asset(ddb, "db3", asset_id, f"{asset_id}/")


@pytest.mark.unit
class TestResumeAndLimit:
    def test_resume_after_a_crash_continues_after_the_last_asset_processed(self, world, monkeypatch):
        ddb, s3, _, cfg, tmp_path = world
        _more_assets(ddb, s3, 5)  # 7 assets in all
        monkeypatch.setattr(HB, "PAGE_SIZE", 3)
        real = HB.backfill_asset
        calls = []

        def _interrupt(*args, **kwargs):
            calls.append(1)
            if len(calls) == 5:  # in the middle of the second page
                raise RuntimeError("interrupted")
            return real(*args, **kwargs)

        monkeypatch.setattr(HB, "backfill_asset", _interrupt)
        with pytest.raises(RuntimeError):
            HB.run_backfill(ddb, s3, cfg, dry_run=False)
        monkeypatch.setattr(HB, "backfill_asset", real)
        resumed = HB.run_backfill(ddb, s3, cfg, dry_run=False, resume=True)

        reports, lines = _report_lines(tmp_path)
        assert len(reports) == 1  # the resumed run appends to the report of the run it continues
        assert sorted(line["assetId"] for line in lines) == sorted({line["assetId"] for line in lines})
        assert len(lines) == 7 == resumed["assets-scanned"]
        assert resumed["written"] == len(_rows(ddb)) - 1  # every row but bucket sync's one
        assert resumed[HB.RESUMED_ASSETS] == 4 and not resumed[HB.STOPPED_AT_LIMIT]

    def test_a_limit_run_says_it_stopped_and_resume_reports_each_asset_once(self, world, monkeypatch):
        """The first run stops in the middle of a page; it says so, and the resumed run neither reports those
        assets again nor counts their rows twice."""
        ddb, s3, _, cfg, tmp_path = world
        _more_assets(ddb, s3, 5)
        monkeypatch.setattr(HB, "PAGE_SIZE", 3)

        first = HB.run_backfill(ddb, s3, cfg, dry_run=False, limit=4)
        assert first["assets-scanned"] == 4 and first[HB.STOPPED_AT_LIMIT] == 1
        assert HB.exit_status(first) == 0
        assert HB.outcome(first).startswith("stopped at --limit")
        assert any("STOPPED AT --limit" in line for line in HB.summary_lines(first, False))
        checkpoint = json.load(open(tmp_path / CHECKPOINT.format(mode="execute")))
        assert checkpoint["stoppedAtLimit"] is True and checkpoint["startKey"]

        resumed = HB.run_backfill(ddb, s3, cfg, dry_run=False, resume=True)
        _, lines = _report_lines(tmp_path)
        assert len(lines) == 7 == resumed["assets-scanned"]
        assert len({line["assetId"] for line in lines}) == 7
        assert resumed["written"] == len(_rows(ddb)) - 1
        assert not resumed[HB.STOPPED_AT_LIMIT] and HB.outcome(resumed) == "completed"
        assert any("Resumed after 4 assets" in line for line in HB.summary_lines(resumed, False))

    def test_a_limit_run_that_reaches_the_end_completes(self, world):
        ddb, s3, _, cfg, _ = world
        counts = HB.run_backfill(ddb, s3, cfg, dry_run=False, limit=2)  # exactly the two assets
        assert counts["assets-scanned"] == 2 and not counts[HB.STOPPED_AT_LIMIT]
        assert HB.outcome(counts) == "completed"

    def test_a_resume_with_a_limit_counts_the_limit_from_this_run(self, world, monkeypatch):
        ddb, s3, _, cfg, _ = world
        _more_assets(ddb, s3, 5)
        monkeypatch.setattr(HB, "PAGE_SIZE", 3)
        HB.run_backfill(ddb, s3, cfg, dry_run=True, limit=2)
        second = HB.run_backfill(ddb, s3, cfg, dry_run=True, resume=True, limit=2)
        assert (second["assets-scanned"], second[HB.RESUMED_ASSETS], second[HB.STOPPED_AT_LIMIT]) == (4, 2, 1)

    def test_a_limit_run_that_also_failed_says_both(self, world, monkeypatch):
        ddb, s3, _, cfg, _ = world
        _more_assets(ddb, s3, 5)
        refused = ClientError({"Error": {"Code": "AccessDenied", "Message": "denied"}}, "HeadObject")
        with patch.object(s3, "head_object", side_effect=refused):
            counts = HB.run_backfill(ddb, s3, cfg, dry_run=False, limit=4)
        assert counts["errors"] and counts[HB.STOPPED_AT_LIMIT]
        result = HB.outcome(counts)
        assert result.startswith("failed (exit 1); stopped at --limit after 4 assets")
        assert "--resume" in result and "retry the errors" in result


def _stop_at_checkpoint(monkeypatch, tmp_path, at, when):
    """Stop the run at the `at`-th checkpoint it saves: `before` saving it, `after` saving it, or `mid-line` (after
    saving it, leaving half a report line in the report, as a stop while writing the line does)."""
    real = HB._write_checkpoint
    calls = []

    def _stop(*args, **kwargs):
        calls.append(1)
        if len(calls) != at:
            return real(*args, **kwargs)
        if when == "before":
            raise RuntimeError("stopped")
        real(*args, **kwargs)
        if when == "mid-line":
            report = [name for name in os.listdir(tmp_path) if name.endswith(".jsonl")][0]
            with open(tmp_path / report, "a", encoding="utf-8") as f:
                f.write('{"databaseId": "db3", "assetId": "x0')
        raise RuntimeError("stopped")

    monkeypatch.setattr(HB, "_write_checkpoint", _stop)
    return real


@pytest.mark.unit
class TestAStopAroundTheCheckpoint:
    """Whenever the run stops, the resumed run reports each asset once and its report agrees with its counts."""

    @pytest.mark.parametrize("when", ["before", "after", "mid-line"])
    def test_each_asset_is_reported_once_and_the_report_agrees_with_the_counts(self, world, monkeypatch, when):
        ddb, s3, _, cfg, tmp_path = world
        _more_assets(ddb, s3, 5)  # 7 assets in all
        monkeypatch.setattr(HB, "PAGE_SIZE", 3)
        real = _stop_at_checkpoint(monkeypatch, tmp_path, 4, when)  # the first asset of the second page
        with pytest.raises(RuntimeError):
            HB.run_backfill(ddb, s3, cfg, dry_run=False)
        monkeypatch.setattr(HB, "_write_checkpoint", real)
        resumed = HB.run_backfill(ddb, s3, cfg, dry_run=False, resume=True)

        reports, lines = _report_lines(tmp_path)  # every line is whole JSON
        assert len(reports) == 1
        assert len(lines) == 7 == len({line["assetId"] for line in lines}) == resumed["assets-scanned"]
        for name in ("versions", "delete-markers", "already-recorded", "written"):
            assert sum(line.get(name, 0) for line in lines) == resumed[name], name
        assert resumed["written"] + resumed["already-recorded"] == len(_rows(ddb))
        if when != "before":
            # The asset was saved before the stop, so its rows are counted as written, once
            assert resumed["written"] == len(_rows(ddb)) - 1  # every row but bucket sync's one


RUNNER = UPGRADE_DIR / "v2.6_to_v2.7_migration.py"


@pytest.mark.unit
class TestTheRunnerRefusesALimitBelowOne:
    """A limit of 0 or less, given as --limit or as the config file's limit, would stop every step before its
    first row."""

    @staticmethod
    def _parse(*argv):
        # --help after the arguments: the parser converts each value as it reaches it, then prints the help
        return subprocess.run([sys.executable, str(RUNNER), *argv, "--help"], capture_output=True, text=True,
                              env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}, timeout=120)

    @pytest.mark.parametrize("value", ["0", "-1", "two"])
    def test_a_limit_below_one_is_refused(self, value):
        result = self._parse("--limit", value)
        assert result.returncode == 2
        assert "at least 1" in result.stderr

    def test_a_limit_of_one_is_accepted(self):
        result = self._parse("--limit", "1")
        assert result.returncode == 0, result.stderr

    @pytest.mark.parametrize("value", [0, -1, "two", True, 2.5], ids=["0", "-1", "two", "true", "2.5"])
    def test_a_config_limit_below_one_is_refused_before_anything_is_read(self, tmp_path, value):
        config = tmp_path / "config.json"
        config.write_text(json.dumps({"limit": value, "dry_run": True}))
        # No AWS access: the config's limit is checked right after the file loads
        result = subprocess.run([sys.executable, str(RUNNER), "--config", str(config)], capture_output=True,
                                text=True, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}, timeout=120)
        assert result.returncode == 2, result.stdout + result.stderr
        assert f"limit in {config}: expected a whole number of at least 1" in result.stderr

    def test_a_config_limit_of_null_or_at_least_one_is_kept(self):
        # The runner is read in its own process: importing it puts its folder on sys.path and sets up logging
        code = ("import importlib.util, sys; "
                f"spec = importlib.util.spec_from_file_location('runner', {str(RUNNER)!r}); "
                "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); "
                "print([m._config_limit(v) for v in (None, 1, 25, '3')])")
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                                env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}, timeout=120)
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip().splitlines()[-1] == "[None, 1, 25, 3]"


@pytest.mark.unit
class TestSystemKeyRule:
    """The step skips only VAMS system data: a reserved name as the first folder below the registration's
    prefix, as `common.s3PathPatterns.is_system_key` does (#650)."""

    def test_the_first_folder_below_the_prefix_is_system_data(self):
        assert HB.is_system_key("pipelines/wf/out.glb")
        assert HB.is_system_key("assets/temp-uploads/abc/a1/m.glb", "assets/")
        assert HB.is_system_key("pipelines/x", "assets/")

    def test_a_reserved_name_deeper_is_asset_data(self):
        assert not HB.is_system_key("a1/src/pipeline/run.py")
        assert not HB.is_system_key("assets/a1/preview/x.png", "assets/")
        assert not HB.is_system_key("exports/workspace/a1/m.glb", "exports/workspace/")
