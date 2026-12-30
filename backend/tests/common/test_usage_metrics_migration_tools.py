# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""The v2.7 to v2.8 usage metrics tools (#3103) against moto copies of the tables.

The tools live in infra/deploymentDataMigration/v2.7_to_v2.8/upgrade/ (``usage_upload_backfill.py``,
``usage_metrics_reconcile.py``, ``usage_metrics_common.py``). The migration tree carries no committed tests (infra
Development Rule 6), so they are tested from the backend's side, like the other migration steps whose result the
backend reads. The modules are loaded by path.

-   upload backfill: a dry run writes nothing; --apply counts only upload rows of a person before the cutover (never
    a workflow, direct or SYSTEM_USER row, nothing at or after the cutover), on live and archived assets, adds to the
    asset and database rows once (marker), keeps a newer live last upload, resumes from its checkpoint, and refuses a
    wrong account or a future cutover.
-   reconcile: each sub-command reports drift in a dry run and repairs it with --apply, a second run changes
    nothing, and a live add or remove that lands between the tool's read and its write makes the tool skip the item
    instead of writing a stale number.
-   the key shapes and attribute names the tools mirror are pinned to the backend's own constants.
"""

import importlib.util
import json
import os
import pathlib
import sys
import threading
from unittest.mock import patch

import boto3
import pytest
from moto import mock_aws

import tests.usageMetricsHarness as harness

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
UPGRADE_DIR = REPO_ROOT / "infra" / "deploymentDataMigration" / "v2.7_to_v2.8" / "upgrade"
TOOLS_DIR = REPO_ROOT / "infra" / "deploymentDataMigration" / "tools"
REGION = "us-east-1"
FAST = ["--max-requests-per-second", "100000", "--settle-seconds", "0"]


def _load(name):
    sys.path.insert(0, str(UPGRADE_DIR))
    sys.path.insert(0, str(TOOLS_DIR))
    try:
        spec = importlib.util.spec_from_file_location(name, UPGRADE_DIR / f"{name}.py")
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules):
            sys.modules[name] = module
            spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(UPGRADE_DIR))
        sys.path.remove(str(TOOLS_DIR))


COMMON = _load("usage_metrics_common")
sys.modules["usage_metrics_common"] = COMMON  # the two tools import it by name when they run
BACKFILL = _load("usage_upload_backfill")
RECONCILE = _load("usage_metrics_reconcile")
for _module in (COMMON, BACKFILL, RECONCILE):
    sys.modules[_module.__name__] = _module


# ---------------------------------------------------------------------------
# Tables
# ---------------------------------------------------------------------------

def _attr(name):
    return {"AttributeName": name, "AttributeType": "S"}


def _create_tables(ddb):
    ddb.create_table(TableName="assets", BillingMode="PAY_PER_REQUEST",
                     AttributeDefinitions=[_attr("databaseId"), _attr("assetId")],
                     KeySchema=[{"AttributeName": "databaseId", "KeyType": "HASH"},
                                {"AttributeName": "assetId", "KeyType": "RANGE"}])
    ddb.create_table(TableName="databases", BillingMode="PAY_PER_REQUEST",
                     AttributeDefinitions=[_attr("databaseId")],
                     KeySchema=[{"AttributeName": "databaseId", "KeyType": "HASH"}])
    ddb.create_table(TableName="metrics", BillingMode="PAY_PER_REQUEST",
                     AttributeDefinitions=[_attr("pk"), _attr("sk")],
                     KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}])
    ddb.create_table(TableName="history", BillingMode="PAY_PER_REQUEST",
                     AttributeDefinitions=[_attr("databaseId:assetId:filePath"), _attr("versionId"),
                                           _attr("databaseId:assetId")],
                     KeySchema=[{"AttributeName": "databaseId:assetId:filePath", "KeyType": "HASH"},
                                {"AttributeName": "versionId", "KeyType": "RANGE"}],
                     GlobalSecondaryIndexes=[{"IndexName": "DatabaseIdAssetIdIndex",
                                              "KeySchema": [{"AttributeName": "databaseId:assetId", "KeyType": "HASH"},
                                                            {"AttributeName": "versionId", "KeyType": "RANGE"}],
                                              "Projection": {"ProjectionType": "ALL"}}])
    ddb.create_table(TableName="favorites", BillingMode="PAY_PER_REQUEST",
                     AttributeDefinitions=[_attr("userId"), _attr("fav"), _attr("scopeKey"), _attr("entityUser")],
                     KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"},
                                {"AttributeName": "fav", "KeyType": "RANGE"}],
                     GlobalSecondaryIndexes=[{"IndexName": "FavoritesByEntityIndex",
                                              "KeySchema": [{"AttributeName": "scopeKey", "KeyType": "HASH"},
                                                            {"AttributeName": "entityUser", "KeyType": "RANGE"}],
                                              "Projection": {"ProjectionType": "KEYS_ONLY"}}])


class World:
    def __init__(self, ddb, sqs, queue_url, tmp_path):
        self.ddb = ddb
        self.sqs = sqs
        self.queue_url = queue_url
        self.tmp = tmp_path
        self.session = boto3.Session(region_name=REGION)

    # -- builders
    def asset(self, database_id, asset_id, archived=False):
        self.ddb.put_item(TableName="assets", Item={
            "databaseId": {"S": database_id + ("#deleted" if archived else "")}, "assetId": {"S": asset_id}})

    def database(self, database_id, deleted=False):
        self.ddb.put_item(TableName="databases", Item={"databaseId": {"S": database_id + ("#deleted" if deleted else "")}})

    def history(self, database_id, asset_id, path, version, source="upload", user="alice", when="2026-12-01T10:00:00Z",
                **extra):
        item = {"databaseId:assetId:filePath": {"S": f"{database_id}:{asset_id}:{path}"}, "versionId": {"S": version},
                "databaseId:assetId": {"S": f"{database_id}:{asset_id}"}, "databaseId": {"S": database_id},
                "assetId": {"S": asset_id}, "filePath": {"S": path}, "changeSource": {"S": source},
                "recordCreated": {"S": "2026-12-20T00:00:00Z"}}
        if when is not None:
            item["s3LastModified"] = {"S": when}
        if user is not None:
            item["changeUserId"] = {"S": user}
        item.update({k: {"S": v} for k, v in extra.items()})
        self.ddb.put_item(TableName="history", Item=item)

    def metrics_row(self, pk, sk, **attributes):
        item = {"pk": {"S": pk}, "sk": {"S": sk}}
        for name, value in attributes.items():
            item[name] = {"N": str(value)} if isinstance(value, int) else {"S": value}
        self.ddb.put_item(TableName="metrics", Item=item)

    def asset_metrics(self, database_id, asset_id, **attributes):
        self.metrics_row(f"A#{database_id}#{asset_id}", "#A", **attributes)

    def file_metrics(self, database_id, asset_id, path, **attributes):
        self.metrics_row(f"A#{database_id}#{asset_id}", f"F#{path}", **attributes)

    def database_metrics(self, database_id, **attributes):
        self.metrics_row(f"D#{database_id}", "#D", **attributes)

    def favorite(self, user, database_id, asset_id, counter=True):
        """A favorite row, written the way the favorites API writes it (row, user counter, asset counter)."""
        fav = f"A#{database_id}#{asset_id}"
        self.ddb.put_item(TableName="favorites", Item={
            "userId": {"S": user}, "fav": {"S": fav}, "databaseId": {"S": database_id}, "assetId": {"S": asset_id},
            "scopeKey": {"S": f"{database_id}#{asset_id}"}, "entityUser": {"S": f"{fav}|{user}"}})
        if counter:
            self.ddb.update_item(TableName="favorites", Key={"userId": {"S": user}, "fav": {"S": "#META"}},
                                 UpdateExpression="ADD favTotal :one", ExpressionAttributeValues={":one": {"N": "1"}})

    def set_counter(self, user, value):
        self.ddb.put_item(TableName="favorites", Item={"userId": {"S": user}, "fav": {"S": "#META"},
                                                       "favTotal": {"N": str(value)}})

    # -- readers
    def get(self, pk, sk):
        return self.ddb.get_item(TableName="metrics", Key={"pk": {"S": pk}, "sk": {"S": sk}}).get("Item")

    def num(self, pk, sk, attribute):
        item = self.get(pk, sk)
        return int(item[attribute]["N"]) if item and attribute in item else None

    def text(self, pk, sk, attribute):
        item = self.get(pk, sk)
        return item[attribute]["S"] if item and attribute in item else None

    def counter(self, user):
        item = self.ddb.get_item(TableName="favorites", Key={"userId": {"S": user}, "fav": {"S": "#META"}},
                                 ConsistentRead=True).get("Item")
        return int(item["favTotal"]["N"]) if item else None

    def favorite_rows(self, user):
        response = self.ddb.query(TableName="favorites", KeyConditionExpression="userId = :u", ConsistentRead=True,
                                  ExpressionAttributeValues={":u": {"S": user}})
        return [i["fav"]["S"] for i in response["Items"] if i["fav"]["S"] != "#META"]

    def snapshot(self):
        return {name: sorted(json.dumps(i, sort_keys=True) for i in self.ddb.scan(TableName=name)["Items"])
                for name in ("metrics", "favorites", "assets", "history")}

    # -- running the tools
    def backfill(self, capsys, *arguments, session=None, limiter=None):
        args = BACKFILL.build_parser().parse_args(
            ["--assets-table", "assets", "--metrics-table", "metrics", "--history-table", "history",
             "--checkpoint-file", str(self.tmp / "backfill-checkpoint.json"), "--max-requests-per-second", "100000",
             *arguments])
        code = BACKFILL.run(args, session=session or self.session, limiter=limiter)
        return code, _last_json(capsys)

    def reconcile(self, capsys, command, *arguments, hooks=None, sleep=None):
        args = RECONCILE.build_parser().parse_args(
            [command, "--assets-table", "assets", "--metrics-table", "metrics", "--favorites-table", "favorites",
             "--databases-table", "databases", "--queue-url", self.queue_url,
             "--checkpoint-file", str(self.tmp / f"{command}-checkpoint.json"), *FAST, *arguments])
        code = RECONCILE.run(args, session=self.session, hooks=hooks, sleep=sleep or (lambda _seconds: None))
        return code, _json_lines(capsys)


def _json_lines(capsys):
    output = capsys.readouterr().out
    return [json.loads(line) for line in output.splitlines() if line.startswith("{")]


def _last_json(capsys):
    lines = _json_lines(capsys)
    return lines[-1] if lines else {}


def _serialize_moto_requests(monkeypatch):
    """Serve one mocked AWS request at a time. The tools scan in parallel segments (threads), and moto's
    in-memory DynamoDB is not thread-safe: `transact_write_items` deep-copies the table while another thread
    writes it ("dictionary changed size during iteration"), which DynamoDB itself never does. Each request
    is atomic in DynamoDB, so serializing the mock's handling keeps that contract; the tools' own threads,
    segments and retries still run concurrently."""
    from moto.core.botocore_stubber import BotocoreStubber

    lock = threading.RLock()
    original = BotocoreStubber.process_request

    def process_request(self, request):
        with lock:
            return original(self, request)

    monkeypatch.setattr(BotocoreStubber, "process_request", process_request)


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    _serialize_moto_requests(monkeypatch)
    with mock_aws():
        ddb = boto3.client("dynamodb", region_name=REGION)
        sqs = boto3.client("sqs", region_name=REGION)
        _create_tables(ddb)
        queue_url = sqs.create_queue(QueueName="usage-metrics")["QueueUrl"]
        yield World(ddb, sqs, queue_url, tmp_path)


CUTOVER = "2026-12-15T00:00:00Z"
APPLY = ["--apply", "--confirm-account", "123456789012"]


# ---------------------------------------------------------------------------
# Upload backfill
# ---------------------------------------------------------------------------

def _history_world(world):
    world.asset("db1", "a1")
    world.asset("db1", "a2", archived=True)
    world.asset("db2", "b1")
    world.database("db1")
    # a1: two counted uploads (alice earlier, bob later), plus every row that must not count.
    world.history("db1", "a1", "/m.glb", "v1", user="alice", when="2026-12-01T10:00:00Z")
    world.history("db1", "a1", "/m.glb", "v2", user="bob", when="2026-12-10T10:00:00.250Z")
    world.history("db1", "a1", "/m.glb", "v3", source="workflowExecution", user="alice", when="2026-12-11T00:00:00Z")
    world.history("db1", "a1", "/m.glb", "v4", source="direct", user=None, when="2026-12-11T00:00:00Z")
    world.history("db1", "a1", "/m.glb", "v5", user="SYSTEM_USER", when="2026-12-12T00:00:00Z")
    world.history("db1", "a1", "/m.glb", "v6", user=None, when="2026-12-12T00:00:00Z")
    world.history("db1", "a1", "/m.glb", "v7", user="carol", when="2026-12-15T00:00:00Z")  # exactly the cutover
    world.history("db1", "a1", "/m.glb", "v8", user="carol", when="2026-12-16T00:00:00Z")  # after
    world.history("db1", "a1", "/m.glb", "v9", source="fileCopy", user="alice", when="2026-12-02T00:00:00Z")
    # a2 is archived: its history is keyed by the original database id and still counts.
    world.history("db1", "a2", "/x.glb", "v1", user="dave", when="2026-12-05T00:00:00Z")
    # b1 has only a row without any time: left out and reported.
    world.history("db2", "b1", "/y.glb", "v1", user="erin", when=None, recordCreated="not a time")
    # An asset that no longer exists keeps history rows; no counter row may appear for it.
    world.history("db1", "gone", "/z.glb", "v1", user="alice", when="2026-12-01T00:00:00Z")


def test_backfill_dry_run_writes_nothing_and_reports(world, capsys):
    _history_world(world)
    before = world.snapshot()
    code, summary = world.backfill(capsys, "--cutover", CUTOVER)
    assert code == 0
    assert world.snapshot() == before
    assert summary["mode"] == "dry-run"
    assert summary["assets-would-write"] == 2 and summary["assets-written"] == 0
    assert summary["uploads-counted"] == 3
    assert summary["uploads-system-user"] == 1 and summary["uploads-no-user"] == 1
    assert summary["uploads-at-or-after-cutover"] == 2 and summary["uploads-undated"] == 1


def test_backfill_apply_counts_the_rule_and_rolls_up(world, capsys):
    _history_world(world)
    code, summary = world.backfill(capsys, "--cutover", CUTOVER, *APPLY)
    assert code == 0 and summary["assets-written"] == 2
    assert world.num("A#db1#a1", "#A", "ulCount") == 2
    assert world.text("A#db1#a1", "#A", "lastUlBy") == "bob"
    assert world.text("A#db1#a1", "#A", "lastUlAt") == "2026-12-10T10:00:00.250Z"
    assert world.text("A#db1#a1", "#A", "ulBackfillCutover") == "2026-12-15T00:00:00.000Z"
    assert world.num("A#db1#a2", "#A", "ulCount") == 1  # archived asset counted
    assert world.get("A#db1#gone", "#A") is None  # no row for an asset that no longer exists
    assert world.get("A#db2#b1", "#A") is None  # nothing countable: no row is created
    assert world.num("D#db1", "#D", "ulCount") == 3
    assert world.text("D#db1", "#D", "lastUlBy") == "bob"


def test_backfill_second_apply_changes_nothing(world, capsys):
    _history_world(world)
    world.backfill(capsys, "--cutover", CUTOVER, *APPLY)
    after_first = world.snapshot()
    code, summary = world.backfill(capsys, "--cutover", CUTOVER, *APPLY)
    assert code == 0
    assert summary["assets-written"] == 0 and summary["assets-already-backfilled"] == 2
    assert world.snapshot()["metrics"] == after_first["metrics"]


def test_backfill_keeps_live_counters_and_a_newer_last_upload(world, capsys):
    _history_world(world)
    world.asset_metrics("db1", "a1", ulCount=5, lastUlAt="2026-12-20T00:00:00.000Z", lastUlBy="live-user")
    world.database_metrics("db1", ulCount=7, lastUlAt="2026-12-20T00:00:00.000Z", lastUlBy="live-user")
    world.backfill(capsys, "--cutover", CUTOVER, *APPLY)
    assert world.num("A#db1#a1", "#A", "ulCount") == 7
    assert world.text("A#db1#a1", "#A", "lastUlBy") == "live-user"
    assert world.num("D#db1", "#D", "ulCount") == 10
    assert world.text("D#db1", "#D", "lastUlAt") == "2026-12-20T00:00:00.000Z"


def test_backfill_catches_up_the_last_upload_after_a_stop_between_count_and_last_actor(world, capsys, monkeypatch):
    _history_world(world)
    real = BACKFILL.write_last_actor
    calls = {"n": 0}

    def stop_first(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("stopped")
        return real(*args, **kwargs)

    monkeypatch.setattr(BACKFILL, "write_last_actor", stop_first)
    code, _ = world.backfill(capsys, "--cutover", CUTOVER, *APPLY)
    assert code == 1  # the stop is an error of that asset
    monkeypatch.setattr(BACKFILL, "write_last_actor", real)
    world.backfill(capsys, "--cutover", CUTOVER, *APPLY)
    assert world.num("A#db1#a1", "#A", "ulCount") == 2  # counted once
    assert world.text("A#db1#a1", "#A", "lastUlBy") == "bob"
    assert world.num("D#db1", "#D", "ulCount") == 3


def test_backfill_transaction_refuses_to_count_twice_when_the_marker_appears_after_the_read(world, capsys, monkeypatch):
    _history_world(world)
    world.backfill(capsys, "--cutover", CUTOVER, *APPLY)
    monkeypatch.setattr(BACKFILL, "existing_marker",
                        lambda *a, **k: {"marker": None, "liveCount": 0, "liveLastAt": None})  # another run wrote it since the read
    code, summary = world.backfill(capsys, "--cutover", CUTOVER, *APPLY)
    assert code == 0 and summary["assets-written"] == 0
    assert world.num("A#db1#a1", "#A", "ulCount") == 2 and world.num("D#db1", "#D", "ulCount") == 3


def _live_before_cutover_world(world):
    _history_world(world)
    # live counting started on 2026-12-08, before the cutover of 12-15: a1 already holds live counts
    world.asset_metrics("db1", "a1", ulCount=4, lastUlAt="2026-12-09T00:00:00.000Z", lastUlBy="live")


def test_backfill_flags_assets_whose_live_counting_started_before_the_cutover(world, capsys):
    _live_before_cutover_world(world)
    before = world.snapshot()
    code, summary = world.backfill(capsys, "--cutover", CUTOVER)
    assert code == 0 and summary["assets-live-before-cutover"] == 1 and world.snapshot() == before


def test_backfill_apply_is_refused_when_live_counting_started_before_the_cutover(world, capsys):
    _live_before_cutover_world(world)
    before = world.snapshot()
    code, _ = world.backfill(capsys, "--cutover", CUTOVER, *APPLY)
    assert code == 2 and world.snapshot() == before


def test_backfill_skip_flagged_leaves_the_flagged_asset_and_writes_the_rest(world, capsys):
    _live_before_cutover_world(world)
    code, summary = world.backfill(capsys, "--cutover", CUTOVER, "--skip-flagged", *APPLY)
    assert code == 0 and summary["assets-skipped-flagged"] == 1 and summary["assets-written"] == 1
    assert world.num("A#db1#a1", "#A", "ulCount") == 4  # untouched
    assert world.num("A#db1#a2", "#A", "ulCount") == 1


def test_backfill_accept_double_count_risk_counts_the_flagged_asset_anyway(world, capsys):
    _live_before_cutover_world(world)
    code, summary = world.backfill(capsys, "--cutover", CUTOVER, "--accept-double-count-risk", *APPLY)
    assert code == 0 and summary["assets-written"] == 2
    assert world.num("A#db1#a1", "#A", "ulCount") == 6


def test_backfill_a_cutover_before_the_first_live_count_raises_no_flag(world, capsys):
    _live_before_cutover_world(world)
    code, summary = world.backfill(capsys, "--cutover", "2026-12-08T00:00:00Z", *APPLY)
    assert code == 0 and summary["assets-live-before-cutover"] == 0


def test_backfill_finds_the_first_live_count(world, capsys):
    world.asset_metrics("db1", "a1", ulCount=2, lastUlAt="2026-12-09T00:00:00.000Z")
    world.asset_metrics("db1", "a2", ulCount=1, lastUlAt="2026-12-07T05:00:00.000Z")
    world.asset_metrics("db1", "a3", ulCount=1, lastUlAt="2026-12-01T00:00:00.000Z", ulBackfillAt="x")  # not live
    code, summary = world.backfill(capsys, "--find-first-live-count")
    assert code == 0 and summary["earliestNewestLiveUpload"] == "2026-12-07T05:00:00.000Z"
    assert summary["earliestFirstLiveUpload"] is None  # no row carries ulFirstAt
    world.asset_metrics("db1", "a4", ulCount=3, lastUlAt="2026-12-20T00:00:00.000Z", ulFirstAt="2026-12-02T00:00:00.000Z")
    code, summary = world.backfill(capsys, "--find-first-live-count")
    assert summary["earliestFirstLiveUpload"] == "2026-12-02T00:00:00.000Z"


def _three_uploads(world):
    world.asset("db1", "a1")
    world.history("db1", "a1", "/m", "v1", user="alice", when="2026-12-05T10:00:00Z")  # before live counting
    world.history("db1", "a1", "/m", "v2", user="bob", when="2026-12-10T10:00:00Z")  # counted live
    world.history("db1", "a1", "/m", "v3", user="bob", when="2026-12-12T10:00:00Z")  # counted live


def test_backfill_heuristic_misses_an_asset_that_kept_uploading_after_the_cutover(world, capsys):
    """Documented limit: without ulFirstAt, an asset whose newest live upload is after the cutover is not flagged,
    and its earlier live uploads are counted again."""
    _three_uploads(world)
    world.asset_metrics("db1", "a1", ulCount=3, lastUlAt="2026-12-20T10:00:00.000Z")
    code, summary = world.backfill(capsys, "--cutover", CUTOVER, *APPLY)
    assert code == 0 and summary["assets-live-before-cutover"] == 0
    assert world.num("A#db1#a1", "#A", "ulCount") == 6


def test_backfill_ulfirstat_catches_the_asset_the_heuristic_misses(world, capsys):
    _three_uploads(world)
    world.asset_metrics("db1", "a1", ulCount=3, lastUlAt="2026-12-20T10:00:00.000Z",
                        ulFirstAt="2026-12-10T10:00:00.000Z")
    before = world.snapshot()
    code, summary = world.backfill(capsys, "--cutover", CUTOVER)
    assert summary["assets-live-before-cutover"] == 1
    code, _ = world.backfill(capsys, "--cutover", CUTOVER, *APPLY)
    assert code == 2 and world.snapshot() == before
    code, summary = world.backfill(capsys, "--cutover", CUTOVER, "--skip-flagged", *APPLY)
    assert summary["assets-skipped-flagged"] == 1 and world.num("A#db1#a1", "#A", "ulCount") == 3
    code, summary = world.backfill(capsys, "--cutover", "2026-12-10T00:00:00Z", *APPLY)  # earlier than ulFirstAt
    assert code == 0 and summary["assets-live-before-cutover"] == 0
    assert world.num("A#db1#a1", "#A", "ulCount") == 4


def test_backfill_ulfirstat_after_the_cutover_is_not_flagged(world, capsys):
    _three_uploads(world)
    world.asset_metrics("db1", "a1", ulCount=1, lastUlAt="2026-12-16T10:00:00.000Z",
                        ulFirstAt="2026-12-16T10:00:00.000Z")
    code, summary = world.backfill(capsys, "--cutover", CUTOVER, *APPLY)
    assert code == 0 and summary["assets-live-before-cutover"] == 0
    assert world.num("A#db1#a1", "#A", "ulCount") == 4


def test_backfill_a_live_last_upload_equal_to_the_cutover_is_not_flagged(world, capsys):
    _three_uploads(world)
    world.asset_metrics("db1", "a1", ulCount=1, lastUlAt="2026-12-15T00:00:00.000Z")
    code, summary = world.backfill(capsys, "--cutover", CUTOVER, *APPLY)
    assert code == 0 and summary["assets-live-before-cutover"] == 0


def test_backfill_ulfirstat_equal_to_the_cutover_is_not_flagged(world, capsys):
    _three_uploads(world)
    world.asset_metrics("db1", "a1", ulCount=1, lastUlAt="2026-12-15T00:00:00.000Z",
                        ulFirstAt="2026-12-15T00:00:00.000Z")
    code, summary = world.backfill(capsys, "--cutover", CUTOVER, *APPLY)
    assert code == 0 and summary["assets-live-before-cutover"] == 0


def test_backfill_a_rerun_after_a_successful_run_is_not_refused(world, capsys):
    """A backfilled asset carries ulCount and a lastUlAt before the cutover; the marker keeps it from being flagged,
    with or without ulFirstAt."""
    _three_uploads(world)
    world.asset_metrics("db1", "a1", ulCount=1, lastUlAt="2026-12-16T10:00:00.000Z",
                        ulFirstAt="2026-12-10T10:00:00.000Z")
    code, _ = world.backfill(capsys, "--cutover", "2026-12-10T00:00:00Z", *APPLY)
    assert code == 0
    snapshot = world.snapshot()
    code, summary = world.backfill(capsys, "--cutover", "2026-12-10T00:00:00Z", *APPLY)
    assert code == 0 and summary["assets-written"] == 0 and summary["assets-live-before-cutover"] == 0
    assert world.snapshot() == snapshot
    # the same for a row flagged by the heuristic only
    world.asset("db1", "a2")
    world.history("db1", "a2", "/m", "v1", user="alice", when="2026-12-05T10:00:00Z")
    world.asset_metrics("db1", "a2", ulCount=1, lastUlAt="2026-12-06T10:00:00.000Z")
    code, _ = world.backfill(capsys, "--cutover", "2026-12-04T00:00:00Z", *APPLY)
    code, summary = world.backfill(capsys, "--cutover", "2026-12-04T00:00:00Z", *APPLY)
    assert code == 0 and summary["assets-live-before-cutover"] == 0


def test_backfill_a_marked_asset_is_not_flagged_even_when_its_last_upload_is_before_the_cutover(world, capsys):
    _three_uploads(world)
    world.asset_metrics("db1", "a1", ulCount=2, lastUlAt="2026-12-05T10:00:00.000Z", ulBackfillAt="2026-12-30T00:00:00.000Z",
                        ulBackfillCutover="2026-12-15T00:00:00.000Z", ulBackfillCount=2)
    code, summary = world.backfill(capsys, "--cutover", CUTOVER, *APPLY)
    assert code == 0 and summary["assets-live-before-cutover"] == 0


def test_backfill_reports_a_marker_written_for_another_cutover(world, capsys):
    _history_world(world)
    world.backfill(capsys, "--cutover", CUTOVER, *APPLY)
    code, summary = world.backfill(capsys, "--cutover", "2026-12-14T00:00:00Z", *APPLY)
    assert summary["assets-cutover-differs"] == 2 and summary["assets-written"] == 0
    assert world.num("A#db1#a1", "#A", "ulCount") == 2


def test_backfill_resumes_from_its_checkpoint_and_matches_a_full_run(world, capsys):
    _history_world(world)
    world.asset("db3", "c1")
    world.history("db3", "c1", "/w.glb", "v1", user="frank", when="2026-12-02T00:00:00Z")
    code, summary = world.backfill(capsys, "--cutover", CUTOVER, "--limit", "1", *APPLY)
    assert code == 0 and summary["assets-scanned"] == 1
    assert (world.tmp / "backfill-checkpoint.json").exists()
    # Resume needs the same arguments: --limit changes the segments, so a plain resume is refused.
    with pytest.raises(SystemExit):
        world.backfill(capsys, "--cutover", CUTOVER, "--resume", *APPLY)
    code, summary = world.backfill(capsys, "--cutover", CUTOVER, "--segments", "1", "--resume", *APPLY)
    assert summary["assets-written"] == 2 and summary["assets-scanned"] == 3  # one asset was done, two follow
    assert world.num("D#db1", "#D", "ulCount") == 3 and world.num("D#db3", "#D", "ulCount") == 1
    assert not (world.tmp / "backfill-checkpoint.json").exists()  # a finished run leaves none


def test_backfill_resume_continues_after_the_saved_page(world, capsys, monkeypatch):
    _history_world(world)
    world.asset("db3", "c1")
    world.history("db3", "c1", "/w.glb", "v1", user="frank", when="2026-12-02T00:00:00Z")
    seen = []
    real = BACKFILL.process_asset

    def fail_on_third(context, database_id, asset_id):
        seen.append((database_id, asset_id))
        if len(seen) == 3:
            raise KeyboardInterrupt()
        return real(context, database_id, asset_id)

    monkeypatch.setattr(BACKFILL, "process_asset", fail_on_third)
    with pytest.raises(KeyboardInterrupt):
        world.backfill(capsys, "--cutover", CUTOVER, "--segments", "1", *APPLY)
    monkeypatch.setattr(BACKFILL, "process_asset", real)
    code, summary = world.backfill(capsys, "--cutover", CUTOVER, "--segments", "1", "--resume", *APPLY)
    assert code == 0
    assert world.num("D#db3", "#D", "ulCount") == 1 and world.num("D#db1", "#D", "ulCount") == 3


def test_backfill_with_parallel_segments_equals_one_segment(world, capsys):
    _history_world(world)
    for index in range(12):
        world.asset("dbp", f"asset-{index:02d}")
        world.history("dbp", f"asset-{index:02d}", "/f", "v1", user="gina", when="2026-12-03T00:00:00Z")
    code, summary = world.backfill(capsys, "--cutover", CUTOVER, "--segments", "3", *APPLY)
    assert code == 0 and summary["errors"] == 0
    assert world.num("D#dbp", "#D", "ulCount") == 12


def test_backfill_rate_limit_is_used(world, capsys):
    _history_world(world)
    sleeps = []
    now = {"t": 0.0}
    limiter = COMMON.RateLimiter(2.0, clock=lambda: now["t"], sleep=lambda seconds: sleeps.append(seconds))
    code, _ = world.backfill(capsys, "--cutover", CUTOVER, *APPLY, limiter=limiter)
    assert code == 0 and limiter.acquired > 5 and sleeps  # the clock never advances, so every request waits


def test_backfill_refuses_a_wrong_account_a_missing_confirmation_and_a_future_cutover(world, capsys):
    _history_world(world)
    before = world.snapshot()
    code, _ = world.backfill(capsys, "--cutover", CUTOVER, "--apply")
    assert code == 2
    code, _ = world.backfill(capsys, "--cutover", CUTOVER, "--apply", "--confirm-account", "999999999999")
    assert code == 2
    code, _ = world.backfill(capsys, "--cutover", "2099-01-01T00:00:00Z", *APPLY)
    assert code == 2
    assert world.snapshot() == before
    code, _ = world.backfill(capsys)  # --cutover has no default
    assert code == 2


def test_backfill_history_pages_are_aggregated_across_pages(world, capsys, monkeypatch):
    world.asset("db1", "a1")
    for index in range(30):
        world.history("db1", "a1", f"/f{index}", f"v{index}", user="alice", when="2026-12-01T00:00:00Z")
    real_query = None
    table = boto3.resource("dynamodb", region_name=REGION).Table("history")
    original = type(table).query

    def small_pages(self, **kwargs):
        kwargs["Limit"] = 4
        return original(self, **kwargs)

    monkeypatch.setattr(type(table), "query", small_pages)
    code, summary = world.backfill(capsys, "--cutover", CUTOVER, *APPLY)
    assert world.num("A#db1#a1", "#A", "ulCount") == 30


# ---------------------------------------------------------------------------
# Reconcile: (a) per-asset favCount
# ---------------------------------------------------------------------------

def test_favorite_counts_dry_run_reports_and_apply_repairs_once(world, capsys):
    world.asset("db1", "a1")
    world.asset("db1", "a2")
    for user in ("u1", "u2", "u3"):
        world.favorite(user, "db1", "a1")
    world.favorite("u1", "db1", "a2")
    world.asset_metrics("db1", "a1", favCount=1)  # drifted: 3 rows
    world.asset_metrics("db1", "a2", favCount=1)  # right
    before = world.snapshot()
    code, lines = world.reconcile(capsys, "favorite-counts")
    assert code == 0 and world.snapshot() == before
    assert lines[-1]["would-fix"] == 1 and lines[-1]["fixed"] == 0
    code, lines = world.reconcile(capsys, "favorite-counts", *APPLY)
    assert lines[-1]["fixed"] == 1
    assert world.num("A#db1#a1", "#A", "favCount") == 3 and world.num("A#db1#a2", "#A", "favCount") == 1
    after = world.snapshot()
    code, lines = world.reconcile(capsys, "favorite-counts", *APPLY)
    assert lines[-1]["fixed"] == 0 and world.snapshot() == after


def test_favorite_counts_skip_an_asset_that_is_gone_and_count_an_archived_one(world, capsys):
    world.asset("db1", "arch", archived=True)
    world.favorite("u1", "db1", "arch")
    world.asset_metrics("db1", "arch", favCount=0)
    world.favorite("u1", "db1", "gone")
    world.asset_metrics("db1", "gone", favCount=5)
    code, lines = world.reconcile(capsys, "favorite-counts", *APPLY)
    assert world.num("A#db1#arch", "#A", "favCount") == 1
    assert world.num("A#db1#gone", "#A", "favCount") == 5  # left to orphan-metrics
    assert lines[-1]["asset-gone-skipped"] == 1


def test_favorite_counts_skip_when_the_index_reads_differently_twice(world, capsys):
    world.asset("db1", "a1")
    world.favorite("u1", "db1", "a1")
    world.asset_metrics("db1", "a1", favCount=0)
    added = {"done": False}

    def lag(_seconds):  # a favorite lands in the index between the two readings
        if not added["done"]:
            added["done"] = True
            world.favorite("u2", "db1", "a1")

    code, lines = world.reconcile(capsys, "favorite-counts", *APPLY, sleep=lag)
    assert lines[-1]["unstable-skipped"] == 1 and lines[-1]["fixed"] == 0
    assert world.num("A#db1#a1", "#A", "favCount") == 0
    code, lines = world.reconcile(capsys, "favorite-counts", *APPLY)
    assert lines[-1]["fixed"] == 1 and world.num("A#db1#a1", "#A", "favCount") == 2


def test_favorite_counts_never_write_a_stale_number_when_a_live_favorite_lands_before_the_write(world, capsys):
    world.asset("db1", "a1")
    world.favorite("u1", "db1", "a1")
    world.asset_metrics("db1", "a1", favCount=0)

    def live_add(**_info):  # the favorites API adds a favorite and counts it, between the tool's read and write
        world.favorite("u2", "db1", "a1")
        world.ddb.update_item(TableName="metrics", Key={"pk": {"S": "A#db1#a1"}, "sk": {"S": "#A"}},
                              UpdateExpression="ADD favCount :one", ExpressionAttributeValues={":one": {"N": "1"}})

    code, lines = world.reconcile(capsys, "favorite-counts", *APPLY, hooks={"before-adjust": live_add})
    assert lines[-1]["changed-during-run"] == 1 and lines[-1]["fixed"] == 0
    assert world.num("A#db1#a1", "#A", "favCount") == 1  # the live write stands; the next run repairs the rest
    code, lines = world.reconcile(capsys, "favorite-counts", *APPLY)
    assert world.num("A#db1#a1", "#A", "favCount") == 2


# ---------------------------------------------------------------------------
# Reconcile: (c) orphan favorites and per-user counters
# ---------------------------------------------------------------------------

def test_user_favorites_delete_rows_of_gone_assets_and_fix_the_counter(world, capsys):
    world.asset("db1", "live")
    world.asset("db1", "arch", archived=True)
    world.favorite("u1", "db1", "live")
    world.favorite("u1", "db1", "arch")
    world.favorite("u1", "db1", "gone1")
    world.favorite("u1", "db1", "gone2")
    world.set_counter("u1", 9)  # also drifted
    world.set_counter("u2", 3)  # a counter with no rows at all
    world.favorite("u3", "db1", "live", counter=False)  # rows with no counter row
    before = world.snapshot()
    code, lines = world.reconcile(capsys, "user-favorites")
    assert world.snapshot() == before
    assert lines[-1]["orphan-favorites"] == 2
    code, lines = world.reconcile(capsys, "user-favorites", *APPLY)
    assert lines[-1]["orphan-favorites-deleted"] == 2
    assert sorted(world.favorite_rows("u1")) == ["A#db1#arch", "A#db1#live"]  # archived is kept
    assert world.counter("u1") == 2
    assert world.counter("u2") == 0
    assert world.counter("u3") == 1
    after = world.snapshot()
    code, lines = world.reconcile(capsys, "user-favorites", *APPLY)
    assert lines[-1]["orphan-favorites"] == 0 and lines[-1]["user-counters-fixed"] == 0
    assert world.snapshot() == after


def test_user_favorites_a_counter_never_goes_negative_when_it_is_already_zero(world, capsys):
    world.asset("db1", "live")
    world.favorite("u1", "db1", "gone", counter=False)
    world.set_counter("u1", 0)
    code, _ = world.reconcile(capsys, "user-favorites", *APPLY)
    assert world.favorite_rows("u1") == [] and world.counter("u1") == 0


def test_user_favorites_a_live_add_between_read_and_write_is_not_overwritten(world, capsys):
    world.asset("db1", "a1")
    world.asset("db1", "a2")
    world.favorite("u1", "db1", "a1")
    world.set_counter("u1", 4)  # drift: one row, counter 4
    state = {"added": False}

    def live_add(**_info):
        if state["added"]:
            return
        state["added"] = True
        world.favorite("u1", "db1", "a2")  # the API: a new row and the counter plus one, in one transaction

    code, lines = world.reconcile(capsys, "user-favorites", *APPLY, hooks={"before-user-counter-write": live_add})
    assert world.counter("u1") == len(world.favorite_rows("u1")) == 2
    assert lines[-1]["user-counters-fixed"] == 1


def test_user_favorites_a_live_remove_never_leaves_a_negative_counter(world, capsys):
    world.asset("db1", "a1")
    world.favorite("u1", "db1", "a1")
    world.set_counter("u1", 3)
    state = {"removed": False}

    def live_remove(**_info):
        if state["removed"]:
            return
        state["removed"] = True
        world.ddb.transact_write_items(TransactItems=[
            {"Delete": {"TableName": "favorites", "Key": {"userId": {"S": "u1"}, "fav": {"S": "A#db1#a1"}}}},
            {"Update": {"TableName": "favorites", "Key": {"userId": {"S": "u1"}, "fav": {"S": "#META"}},
                        "UpdateExpression": "ADD favTotal :m", "ExpressionAttributeValues": {":m": {"N": "-1"}}}}])

    world.reconcile(capsys, "user-favorites", *APPLY, hooks={"before-user-counter-write": live_remove})
    assert world.counter("u1") == len(world.favorite_rows("u1")) == 0


def test_user_favorites_with_parallel_segments_and_many_users(world, capsys):
    world.asset("db1", "live")
    for index in range(40):
        world.favorite(f"user-{index:02d}", "db1", "live")
        world.favorite(f"user-{index:02d}", "db1", "gone")
        if index % 3 == 0:
            world.set_counter(f"user-{index:02d}", 17)
    code, lines = world.reconcile(capsys, "user-favorites", "--segments", "1", *APPLY)
    assert lines[-1]["orphan-favorites-deleted"] == 40 and code == 0
    assert all(world.counter(f"user-{i:02d}") == 1 for i in range(40))


# ---------------------------------------------------------------------------
# Reconcile: (d) orphan metrics
# ---------------------------------------------------------------------------

def test_orphan_metrics_remove_rows_of_gone_assets_only(world, capsys):
    world.asset("db1", "live")
    world.asset("db1", "arch", archived=True)
    for asset_id in ("live", "arch", "gone"):
        world.asset_metrics("db1", asset_id, dlCount=2)
        world.file_metrics("db1", asset_id, "/a.glb", dlCount=1)
    world.database_metrics("db1", dlCount=6)
    world.database_metrics("dbgone", dlCount=1)
    world.database("db1")
    before = world.snapshot()
    code, lines = world.reconcile(capsys, "orphan-metrics")
    assert world.snapshot() == before and lines[-1]["orphan-asset-rows"] == 1 and lines[-1]["orphan-file-rows"] == 1
    code, lines = world.reconcile(capsys, "orphan-metrics", *APPLY, "--delete-orphans")
    assert lines[-1]["deleted"] == 2
    assert world.get("A#db1#gone", "#A") is None and world.get("A#db1#gone", "F#/a.glb") is None
    assert world.get("A#db1#live", "#A") and world.get("A#db1#arch", "F#/a.glb")
    assert world.get("D#dbgone", "#D")  # a database row stays unless --include-databases is given
    code, lines = world.reconcile(capsys, "orphan-metrics", "--include-databases", *APPLY, "--delete-orphans")
    assert world.get("D#dbgone", "#D") is None and world.get("D#db1", "#D")


def test_orphan_metrics_apply_needs_delete_orphans_and_dry_run_reports_the_downloads_lost(world, capsys):
    world.asset("db1", "live")
    world.asset_metrics("db1", "gone", dlCount=7)
    code, lines = world.reconcile(capsys, "orphan-metrics")
    assert lines[-1]["download-counts-removed"] == 7
    code, _ = world.reconcile(capsys, "orphan-metrics", *APPLY)
    assert code == 2 and world.get("A#db1#gone", "#A")
    code, _ = world.reconcile(capsys, "all", *APPLY)
    assert code == 2 and world.get("A#db1#gone", "#A")


def _documented_apply_arguments():
    """The reconcile apply command exactly as the upgrade README and the upgrade guide print it, minus the
    environment-specific values, so the docs and the tool cannot drift apart."""
    root = pathlib.Path(__file__).resolve().parents[3]
    pages = [root / "infra/deploymentDataMigration/v2.7_to_v2.8/upgrade/v2.7_to_v2.8_migration_README.md",
             root / "documentation/docusaurus-site/docs/deployment/update-the-solution.md"]
    found = []
    for page in pages:
        for line in page.read_text().splitlines():
            if "usage_metrics_reconcile.py all" in line and "--apply" in line:
                found.append(line.strip())
    assert len(found) == 2, found
    arguments = []
    for line in found:
        tokens = line.split()
        arguments.append([t for t in tokens[tokens.index("all") + 1:]])
    return arguments


def test_documented_apply_command_runs_without_delete_orphans_when_there_are_no_orphans(world, capsys):
    for tokens in _documented_apply_arguments():
        assert "--delete-orphans" not in tokens
        flags = [t for t in tokens if t.startswith("--") and t not in ("--resource-prefix", "--region", "--confirm-account")]
        assert flags == ["--apply"], flags
    world.asset("db1", "live")
    world.asset_metrics("db1", "live", dlCount=3)
    code, lines = world.reconcile(capsys, "all", "--apply", *APPLY)
    assert code == 0, lines


def test_documented_apply_command_is_refused_whole_when_orphans_exist(world, capsys):
    world.asset("db1", "live")
    world.asset_metrics("db1", "gone", dlCount=7)
    code, _ = world.reconcile(capsys, "all", *APPLY)
    assert code == 2 and world.get("A#db1#gone", "#A")
    code, _ = world.reconcile(capsys, "all", *APPLY, "--delete-orphans")
    assert code == 0 and world.get("A#db1#gone", "#A") is None


def _file_world(world):
    """Asset `live` at `live/` in bucket `vams-b1` (registered as bucket id `reg`), with files /here.glb and
    /archived.glb (archived: a delete marker) in S3; rows exist for those and for /moved.glb (no file)."""
    world.ddb.create_table(TableName="buckets", BillingMode="PAY_PER_REQUEST",
                           AttributeDefinitions=[_attr("bucketId"), _attr("bucketName:baseAssetsPrefix")],
                           KeySchema=[{"AttributeName": "bucketId", "KeyType": "HASH"},
                                      {"AttributeName": "bucketName:baseAssetsPrefix", "KeyType": "RANGE"}])
    world.ddb.put_item(TableName="buckets", Item={"bucketId": {"S": "reg"}, "bucketName:baseAssetsPrefix": {"S": "vams-b1:/"},
                                                  "bucketName": {"S": "vams-b1"}})
    world.ddb.put_item(TableName="assets", Item={
        "databaseId": {"S": "db1"}, "assetId": {"S": "live"}, "bucketId": {"S": "reg"},
        "assetLocation": {"M": {"Key": {"S": "live/"}}}})
    world.ddb.put_item(TableName="assets", Item={
        "databaseId": {"S": "db1"}, "assetId": {"S": "nolocation"}})
    s3 = boto3.client("s3", region_name=REGION)
    s3.create_bucket(Bucket="vams-b1")
    s3.put_bucket_versioning(Bucket="vams-b1", VersioningConfiguration={"Status": "Enabled"})
    s3.put_object(Bucket="vams-b1", Key="live/here.glb", Body=b"x")
    s3.put_object(Bucket="vams-b1", Key="live/archived.glb", Body=b"x")
    s3.delete_object(Bucket="vams-b1", Key="live/archived.glb")
    for path in ("/here.glb", "/archived.glb", "/moved.glb"):
        world.file_metrics("db1", "live", path, dlCount=3)
    world.file_metrics("db1", "nolocation", "/x.glb", dlCount=3)
    world.metrics_row("A#db1#live", "F#sha256:" + "ab" * 32, dlCount=1)
    return s3


def test_orphan_file_rows_report_then_delete_only_rows_whose_file_is_gone(world, capsys):
    _file_world(world)
    before = world.snapshot()
    code, lines = world.reconcile(capsys, "orphan-file-rows", "--buckets-table", "buckets")
    assert code == 0 and world.snapshot() == before
    assert lines[-1]["orphan-file-rows"] == 1 and lines[-1]["download-counts-removed"] == 3
    assert lines[-1]["unverified"] == 1 and lines[-1]["hashed-skipped"] == 1
    code, _ = world.reconcile(capsys, "orphan-file-rows", "--buckets-table", "buckets", *APPLY)
    assert code == 2 and world.get("A#db1#live", "F#/moved.glb")  # needs --delete-orphans
    code, lines = world.reconcile(capsys, "orphan-file-rows", "--buckets-table", "buckets", *APPLY,
                                  "--delete-orphans")
    assert code == 0 and lines[-1]["deleted"] == 1
    assert world.get("A#db1#live", "F#/moved.glb") is None
    assert world.get("A#db1#live", "F#/here.glb") and world.get("A#db1#live", "F#/archived.glb")
    assert world.get("A#db1#nolocation", "F#/x.glb")  # could not be checked: kept
    code, lines = world.reconcile(capsys, "orphan-file-rows", "--buckets-table", "buckets")
    assert lines[-1]["orphan-file-rows"] == 0


def test_orphan_file_rows_keep_every_row_when_the_bucket_cannot_be_read(world, capsys, monkeypatch):
    _file_world(world)

    def refused(self, *args, **kwargs):
        raise RuntimeError("AccessDenied")
    monkeypatch.setattr(RECONCILE.S3FileChecker, "__init__", lambda self, ctx: setattr(self, "ctx", ctx) or None)
    monkeypatch.setattr(RECONCILE.S3FileChecker, "exists", lambda self, *a, **k: None)
    code, lines = world.reconcile(capsys, "orphan-file-rows", "--buckets-table", "buckets", *APPLY,
                                  "--delete-orphans")
    assert code == 0 and lines[-1]["deleted"] == 0 and lines[-1]["orphan-file-rows"] == 0
    assert world.get("A#db1#live", "F#/moved.glb")


def test_orphan_file_rows_skip_a_file_that_came_back_before_the_delete(world, capsys):
    s3 = _file_world(world)

    def recreate(**info):
        s3.put_object(Bucket="vams-b1", Key="live/moved.glb", Body=b"back")
    code, lines = world.reconcile(capsys, "orphan-file-rows", "--buckets-table", "buckets", *APPLY,
                                  "--delete-orphans", hooks={"orphan-file-before-recheck": recreate})
    assert lines[-1]["deleted"] == 0 and world.get("A#db1#live", "F#/moved.glb")


def test_orphan_file_rows_do_not_delete_a_row_a_live_counter_wrote_after_it_was_read(world, capsys):
    _file_world(world)

    def live_counter(**info):
        world.ddb.update_item(TableName="metrics", Key={"pk": {"S": "A#db1#live"}, "sk": {"S": "F#/moved.glb"}},
                              UpdateExpression="ADD dlCount :one", ExpressionAttributeValues={":one": {"N": "1"}})
    code, lines = world.reconcile(capsys, "orphan-file-rows", "--buckets-table", "buckets", *APPLY,
                                  "--delete-orphans", hooks={"before-orphan-file-delete": live_counter})
    assert lines[-1]["changed-during-run"] == 1 and world.num("A#db1#live", "F#/moved.glb", "dlCount") == 4


def test_orphan_metrics_skip_an_asset_created_again_between_the_page_check_and_the_delete(world, capsys):
    world.asset("db1", "live")
    world.asset_metrics("db1", "back", dlCount=3)

    def recreate(**_info):
        world.asset("db1", "back")  # the id is created again after the page was checked

    code, lines = world.reconcile(capsys, "orphan-metrics", *APPLY, "--delete-orphans",
                                  hooks={"orphan-before-recheck": recreate})
    assert lines[-1]["recreated-skipped"] == 1 and lines[-1]["deleted"] == 0
    assert world.num("A#db1#back", "#A", "dlCount") == 3


def test_orphan_metrics_do_not_delete_a_row_a_live_counter_wrote_after_it_was_read(world, capsys):
    world.asset("db1", "live")
    world.asset_metrics("db1", "gone", dlCount=3)
    world.file_metrics("db1", "gone", "/a.glb", dlCount=1)
    seen = {"n": 0}

    def live_counter(key, **_info):
        seen["n"] += 1
        if seen["n"] == 1:  # a counter moves, then a new attribute appears on the other row
            world.ddb.update_item(TableName="metrics", Key=key, UpdateExpression="ADD dlCount :one",
                                  ExpressionAttributeValues={":one": {"N": "1"}})
        elif seen["n"] == 2:
            world.ddb.update_item(TableName="metrics", Key=key, UpdateExpression="SET lastDlAt = :t",
                                  ExpressionAttributeValues={":t": {"S": "2026-12-25T00:00:00.000Z"}})

    code, lines = world.reconcile(capsys, "orphan-metrics", *APPLY, "--delete-orphans",
                                  hooks={"before-orphan-delete": live_counter})
    assert lines[-1]["changed-during-run"] == 2 and lines[-1]["deleted"] == 0
    assert world.get("A#db1#gone", "#A") and world.get("A#db1#gone", "F#/a.glb")


def test_the_counter_attribute_list_matches_the_registry():
    registry = harness.load()["common.usageMetricsRegistry"]
    expected = set(registry.all_attribute_names())
    assert expected <= set(COMMON.ALL_COUNTER_ATTRIBUTES)
    assert set(COMMON.ALL_COUNTER_ATTRIBUTES) - expected == {"ulBackfillAt", "ulBackfillCutover", "ulBackfillCount",
                                                              "ulFirstAt"}


def test_rollup_dry_run_reports_how_much_a_repair_would_lower(world, capsys):
    _rollup_world(world)
    code, lines = world.reconcile(capsys, "download-rollups")
    # downloads are history: a database total above its assets' sum is kept, never lowered
    assert lines[-1]["lowered-total"] == 0 and lines[-1]["history-kept"] == 100 - 7
    code, lines = world.reconcile(capsys, "database-favorite-counts")
    assert lines[-1]["lowered-total"] == 5


def test_orphan_database_row_is_deleted_only_with_the_flag_and_the_condition(world, capsys):
    world.asset("db1", "live")
    world.database_metrics("dbgone", dlCount=9, ulCount=4)

    def bump(key, **_info):
        world.ddb.update_item(TableName="metrics", Key=key, UpdateExpression="ADD ulCount :o",
                              ExpressionAttributeValues={":o": {"N": "1"}})

    code, lines = world.reconcile(capsys, "orphan-metrics", *APPLY, "--delete-orphans", "--include-databases",
                                  hooks={"before-orphan-delete": bump})
    assert lines[-1]["changed-during-run"] == 1 and world.get("D#dbgone", "#D")
    code, lines = world.reconcile(capsys, "orphan-metrics", *APPLY, "--delete-orphans", "--include-databases")
    assert lines[-1]["deleted"] == 1 and not world.get("D#dbgone", "#D")


def test_dry_run_of_all_writes_nothing(world, capsys):
    _history_world(world)
    world.asset_metrics("db1", "gone", dlCount=3)
    world.favorite("u", "db1", "gone")
    world.set_counter("u", 5)
    before = world.snapshot()
    code, _ = world.reconcile(capsys, "all", "--delete-orphans")
    assert world.snapshot() == before


def test_orphan_metrics_keep_a_soft_deleted_database(world, capsys):
    world.database("dbsoft", deleted=True)
    world.database_metrics("dbsoft", dlCount=3)
    world.reconcile(capsys, "orphan-metrics", "--include-databases", *APPLY, "--delete-orphans")
    assert world.get("D#dbsoft", "#D")


def test_apply_is_refused_when_the_asset_table_is_empty(world, capsys):
    world.asset_metrics("db1", "a1", dlCount=4)
    code, _ = world.reconcile(capsys, "orphan-metrics", *APPLY)
    assert code == 2 and world.get("A#db1#a1", "#A")
    code, _ = world.reconcile(capsys, "orphan-metrics", "--allow-empty-asset-table", *APPLY, "--delete-orphans")
    assert world.get("A#db1#a1", "#A") is None


# ---------------------------------------------------------------------------
# Reconcile: (b) (e) (f) database roll-ups
# ---------------------------------------------------------------------------

def _rollup_world(world):
    world.asset("db1", "a1")
    world.asset("db1", "a2")
    world.asset("db1", "arch", archived=True)
    world.asset_metrics("db1", "a1", favCount=2, ulCount=3, wfCount=1, lastUlAt="2026-12-10T00:00:00.000Z",
                        lastUlBy="alice", lastWfAt="2026-12-11T00:00:00.000Z", dlCount=4, dlFileCount=9)
    world.asset_metrics("db1", "a2", favCount=1, ulCount=2, lastUlAt="2026-12-12T00:00:00.000Z", lastUlBy="bob",
                        dlCount=1, dlFileCount=1)
    world.asset_metrics("db1", "arch", favCount=1, ulCount=1, dlCount=2, dlFileCount=2)
    world.asset_metrics("db1", "gone", favCount=50, ulCount=50, dlCount=50)  # not part of any sum
    world.database_metrics("db1", favCount=9, ulCount=1, wfCount=7, lastUlAt="2026-12-01T00:00:00.000Z",
                           lastUlBy="old", dlCount=100)


def test_database_favorite_counts_sum_the_assets_that_exist(world, capsys):
    _rollup_world(world)
    before = world.snapshot()
    code, lines = world.reconcile(capsys, "database-favorite-counts")
    assert world.snapshot() == before and lines[-1]["would-fix"] == 1
    code, lines = world.reconcile(capsys, "database-favorite-counts", *APPLY)
    assert world.num("D#db1", "#D", "favCount") == 4  # 2 + 1 + 1 (archived assets keep theirs)
    after = world.snapshot()
    code, lines = world.reconcile(capsys, "database-favorite-counts", *APPLY)
    assert lines[-1]["fixed"] == 0 and world.snapshot() == after


def test_database_rollups_fix_uploads_and_workflows_and_move_the_last_forward_only(world, capsys):
    _rollup_world(world)
    world.reconcile(capsys, "database-rollups", *APPLY)
    # uploads are raised to the assets' sum; the workflow total (7, above the sum of 1) is history and stays
    assert world.num("D#db1", "#D", "ulCount") == 6 and world.num("D#db1", "#D", "wfCount") == 7
    assert world.text("D#db1", "#D", "lastUlAt") == "2026-12-12T00:00:00.000Z"
    assert world.text("D#db1", "#D", "lastUlBy") == "bob"
    world.database_metrics("db1", favCount=0, ulCount=6, wfCount=1, lastUlAt="2026-12-30T00:00:00.000Z", lastUlBy="live")
    world.reconcile(capsys, "database-rollups", *APPLY)
    assert world.text("D#db1", "#D", "lastUlBy") == "live"  # a newer live value is never lowered


def test_download_rollups_are_report_only_unless_asked(world, capsys):
    _rollup_world(world)
    before = world.snapshot()
    code, lines = world.reconcile(capsys, "download-rollups", *APPLY)
    assert world.snapshot() == before and lines[-1]["databases-drifted"] == 1 and lines[-1]["fixed"] == 0
    assert world.num("D#db1", "#D", "dlCount") == 100
    code, lines = world.reconcile(capsys, "download-rollups", "--fix-rollups", *APPLY)
    # the download total above the assets' sum is history (kept); a missing file count is raised to the sum
    assert world.num("D#db1", "#D", "dlCount") == 100 and world.num("D#db1", "#D", "dlFileCount") == 12


def test_rollup_repair_skips_a_database_whose_value_moved_before_the_write(world, capsys):
    _rollup_world(world)

    fired = {"done": False}

    def live_event(**_info):  # the aggregator adds one upload to the database after the tool read
        if fired["done"]:
            return
        fired["done"] = True
        world.ddb.update_item(TableName="metrics", Key={"pk": {"S": "D#db1"}, "sk": {"S": "#D"}},
                              UpdateExpression="ADD ulCount :one", ExpressionAttributeValues={":one": {"N": "1"}})

    code, lines = world.reconcile(capsys, "database-rollups", *APPLY, hooks={"before-adjust": live_event})
    assert lines[-1]["changed-during-run"] >= 1
    assert world.num("D#db1", "#D", "ulCount") == 2  # the tool wrote nothing over the live write
    code, lines = world.reconcile(capsys, "database-rollups", *APPLY)
    assert world.num("D#db1", "#D", "ulCount") == 6


def test_rollup_repair_skips_a_database_whose_assets_changed_between_the_two_scans(world, capsys, monkeypatch):
    _rollup_world(world)
    real = RECONCILE.scan_rollup_state
    calls = {"n": 0}

    def changing(ctx, attributes, lasts):
        state = real(ctx, attributes, lasts)
        calls["n"] += 1
        if calls["n"] == 1:  # an upload lands on an asset (and, later, its database) after the first scan
            world.ddb.update_item(TableName="metrics", Key={"pk": {"S": "A#db1#a1"}, "sk": {"S": "#A"}},
                                  UpdateExpression="ADD ulCount :one", ExpressionAttributeValues={":one": {"N": "1"}})
        return state

    monkeypatch.setattr(RECONCILE, "scan_rollup_state", changing)
    code, lines = world.reconcile(capsys, "database-rollups", *APPLY)
    assert lines[-1]["unstable-skipped"] >= 1
    assert world.num("D#db1", "#D", "ulCount") == 1  # nothing was written for the unstable attribute


def test_rollup_repair_waits_for_an_empty_queue(world, capsys):
    _rollup_world(world)
    world.sqs.send_message(QueueUrl=world.queue_url, MessageBody="{}")
    code, _ = world.reconcile(capsys, "database-rollups", *APPLY)
    assert code == 2 and world.num("D#db1", "#D", "ulCount") == 1
    code, _ = world.reconcile(capsys, "database-rollups", "--skip-queue-check", *APPLY)
    assert code == 0 and world.num("D#db1", "#D", "ulCount") == 6


def test_rollup_state_grows_with_databases_not_rows(world, capsys):
    for index in range(3):
        world.database_metrics(f"db{index}", ulCount=0)
    for index in range(300):
        world.asset(f"db{index % 3}", f"asset-{index:03d}")
        world.asset_metrics(f"db{index % 3}", f"asset-{index:03d}", ulCount=1)
    args = RECONCILE.build_parser().parse_args(
        ["database-rollups", "--assets-table", "assets", "--metrics-table", "metrics", *FAST])
    tables = COMMON.Tables(world.session, args)
    ctx = RECONCILE.Context(args, tables, COMMON.RateLimiter(100000), COMMON.Report(None))
    state = RECONCILE.scan_rollup_state(ctx, ("ulCount",), {})
    assert len(state.sums) == 3 and all(entry["ulCount"] == 100 for entry in state.sums.values())


def test_all_runs_every_repair_in_order(world, capsys):
    _rollup_world(world)
    world.favorite("u1", "db1", "a1")
    world.favorite("u2", "db1", "a1")
    world.favorite("u1", "db1", "a2")
    world.favorite("u1", "db1", "arch")
    world.favorite("u1", "db1", "gone")
    world.asset_metrics("db1", "a1", favCount=2, ulCount=3, wfCount=1, dlCount=4, dlFileCount=9)
    world.asset_metrics("db1", "a2", favCount=0, ulCount=2, dlCount=1, dlFileCount=1)
    world.asset_metrics("db1", "arch", favCount=1, ulCount=1, dlCount=2, dlFileCount=2)
    code, lines = world.reconcile(capsys, "all", *APPLY, "--fix-rollups", "--delete-orphans")
    assert code == 0
    assert [line["step"] for line in lines] == ["user-favorites", "orphan-metrics", "orphan-file-rows", "favorite-counts",
                                                 "database-favorite-counts", "database-rollups", "download-rollups"]
    assert world.get("A#db1#gone", "#A") is None
    assert world.counter("u1") == 3
    assert world.num("A#db1#a2", "#A", "favCount") == 1
    assert world.num("D#db1", "#D", "favCount") == 4
    assert world.num("D#db1", "#D", "ulCount") == 6
    assert world.num("D#db1", "#D", "dlCount") == 100  # history: above the assets' sum, kept
    again = world.snapshot()
    code, lines = world.reconcile(capsys, "all", *APPLY, "--fix-rollups", "--delete-orphans")
    assert code == 0 and world.snapshot() == again


def test_fail_on_drift_exits_3_in_a_dry_run(world, capsys):
    _rollup_world(world)
    code, _ = world.reconcile(capsys, "database-rollups", "--fail-on-drift")
    assert code == 3


# ---------------------------------------------------------------------------
# Live traffic interleaved with a repair
# ---------------------------------------------------------------------------

class InterleavingLimiter(COMMON.RateLimiter):
    """Runs one random live favorite add or remove before every request the tool makes, so a live change lands
    between each read and write the tool does. The live operation keeps the invariant the API keeps: the row, the
    user's counter and the asset's count change together."""

    def __init__(self, world, seed):
        super().__init__(1e9, sleep=lambda _s: None)
        import random
        self.world = world
        self.random = random.Random(seed)
        self.assets = [("db1", "a1"), ("db1", "a2"), ("db1", "arch")]
        self.users = [f"user-{i}" for i in range(6)]
        self.operations = 0
        self.negative = 0
        self.busy = False

    def acquire(self, units=1):
        super().acquire(units)
        if self.busy:
            return
        self.busy = True
        try:
            user = self.random.choice(self.users)
            database_id, asset_id = self.random.choice(self.assets)
            fav = f"A#{database_id}#{asset_id}"
            ddb = self.world.ddb
            exists = ddb.get_item(TableName="favorites", ConsistentRead=True,
                                  Key={"userId": {"S": user}, "fav": {"S": fav}}).get("Item")
            if self.random.random() < 0.5 and not exists:
                self.world.favorite(user, database_id, asset_id)
                ddb.update_item(TableName="metrics", Key={"pk": {"S": f"A#{database_id}#{asset_id}"}, "sk": {"S": "#A"}},
                                UpdateExpression="ADD favCount :one", ExpressionAttributeValues={":one": {"N": "1"}})
                self.operations += 1
            elif exists:
                ddb.delete_item(TableName="favorites", Key={"userId": {"S": user}, "fav": {"S": fav}})
                ddb.update_item(TableName="favorites", Key={"userId": {"S": user}, "fav": {"S": "#META"}},
                                UpdateExpression="ADD favTotal :m", ExpressionAttributeValues={":m": {"N": "-1"}})
                ddb.update_item(TableName="metrics", Key={"pk": {"S": f"A#{database_id}#{asset_id}"}, "sk": {"S": "#A"}},
                                UpdateExpression="ADD favCount :m", ExpressionAttributeValues={":m": {"N": "-1"}})
                self.operations += 1
            counter = self.world.counter(user)
            if counter is not None and counter < 0:
                self.negative += 1
        finally:
            self.busy = False


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_a_repair_with_live_adds_and_removes_between_every_request_ends_consistent(world, capsys, seed):
    for asset_id, archived in (("a1", False), ("a2", False), ("arch", True)):
        world.asset("db1", asset_id, archived=archived)
        world.asset_metrics("db1", asset_id, favCount=7)  # all drifted
    world.database_metrics("db1", favCount=40)
    for user in ("user-0", "user-1", "user-2"):
        world.favorite(user, "db1", "a1")
        world.favorite(user, "db1", "gone")
        world.set_counter(user, 9)
    limiter = InterleavingLimiter(world, seed)
    args = RECONCILE.build_parser().parse_args(
        ["all", "--assets-table", "assets", "--metrics-table", "metrics", "--favorites-table", "favorites",
         "--databases-table", "databases", "--queue-url", world.queue_url, "--segments", "1",
         "--checkpoint-file", str(world.tmp / "live-checkpoint.json"), *FAST, *APPLY, "--delete-orphans"])
    code = RECONCILE.run(args, session=world.session, limiter=limiter, sleep=lambda _s: None)
    capsys.readouterr()
    assert code == 0 and limiter.operations > 20 and limiter.negative == 0
    # Traffic stops; one more quiet run reaches the exact state, and a further run changes nothing.
    for _ in range(2):
        code, _lines = world.reconcile(capsys, "all", *APPLY, "--delete-orphans")
        assert code == 0
    settled = world.snapshot()
    code, _lines = world.reconcile(capsys, "all", *APPLY, "--delete-orphans")
    assert world.snapshot() == settled
    for user in limiter.users:
        rows = world.favorite_rows(user)
        assert (world.counter(user) or 0) == len(rows)
    for asset_id in ("a1", "a2", "arch"):
        stored = world.num(f"A#db1#{asset_id}", "#A", "favCount") or 0
        rows = sum(1 for user in limiter.users if f"A#db1#{asset_id}" in world.favorite_rows(user))
        assert stored == rows
    assert (world.num("D#db1", "#D", "favCount") or 0) == sum(
        world.num(f"A#db1#{a}", "#A", "favCount") or 0 for a in ("a1", "a2", "arch"))


# ---------------------------------------------------------------------------
# Key shapes pinned to the backend
# ---------------------------------------------------------------------------

def test_key_shapes_and_attribute_names_match_the_backend_constants():
    modules = harness.load()
    usage = modules["common.usageMetrics"]
    registry = modules["common.usageMetricsRegistry"]
    # table keys
    assert usage.asset_key("db1", "a1") == ("A#db1#a1", COMMON.ASSET_SORT_KEY)
    assert usage.database_key("db1") == ("D#db1", COMMON.DATABASE_SORT_KEY)
    assert usage.file_key("db1", "a1", "/x.glb") == ("A#db1#a1", COMMON.FILE_SORT_PREFIX + "/x.glb")
    assert COMMON.split_asset_partition(usage.asset_key("db1", "a1")[0]) == ("db1", "a1")
    assert COMMON.ASSET_PARTITION_PREFIX == "A#" and COMMON.DATABASE_PARTITION_PREFIX == "D#"
    # attribute names
    ul, wf, fav = registry.get_metric("ul"), registry.get_metric("wf"), registry.get_metric("fav")
    assert (COMMON.UL_COUNT, COMMON.UL_LAST_AT, COMMON.UL_LAST_BY) == (ul.count_attr, ul.last_at_attr, ul.last_by_attr)
    assert (COMMON.WF_COUNT, COMMON.WF_LAST_AT) == (wf.count_attr, wf.last_at_attr)
    assert COMMON.FAV_COUNT == fav.count_attr
    dl, viewer = registry.get_metric("dl"), registry.get_metric("dlViewer")
    expected = [dl.count_attr, dl.extra_attr(dl.extra_counters[0]), viewer.count_attr,
                viewer.extra_attr(viewer.extra_counters[0])]
    assert list(COMMON.DOWNLOAD_COUNTERS) == expected
    for metric_id, (counts, last_at, last_by) in COMMON.ROLLUP_METRICS.items():
        metric = registry.get_metric(metric_id)
        assert counts == (metric.count_attr,) and last_at == metric.last_at_attr and last_by == metric.last_by_attr
    # the time format of a last-at value
    models = modules["models.usageMetrics"]
    from datetime import datetime, timezone
    moment = datetime(2026, 12, 1, 10, 0, 0, 250000, tzinfo=timezone.utc)
    assert COMMON.format_event_time(moment) == models.format_event_time(moment)
    # the change source and the system user
    from common.s3MetadataKeys import VAMS_CHANGE_SOURCE_UPLOAD  # the real module, loaded by the backend path setup
    assert COMMON.HISTORY_CHANGE_SOURCE_UPLOAD == VAMS_CHANGE_SOURCE_UPLOAD
    # every SSM key the tools resolve exists
    lookup_keys = {value for name, value in vars(BACKFILL.ResourceParamKeys).items() if name.isupper()}
    for key in ("dynamoTables/usageMetricsStorage", "dynamoTables/userFavoritesStorage", "dynamoTables/assetStorage",
                "dynamoTables/assetFileVersionHistoryStorage", "dynamoTables/databaseStorage",
                "sqsQueues/usageMetricsQueue"):
        assert key in lookup_keys


def test_the_history_index_and_key_names_match_the_storage_stack():
    source = (REPO_ROOT / "infra" / "lib" / "nestedStacks" / "storage" / "storageBuilder-nestedStack.ts").read_text()
    assert f'indexName: "{COMMON.HISTORY_BY_ASSET_INDEX}"' in source
    assert f'name: "{COMMON.HISTORY_BY_ASSET_PK}"' in source


def _plain(typed):
    from boto3.dynamodb.types import TypeDeserializer
    deserializer = TypeDeserializer()
    return {name: deserializer.deserialize(value) for name, value in typed.items()}


def test_the_favorites_names_match_the_favorites_code(world, monkeypatch):
    """Pins the symbols and attribute names the reconcile tool mirrors to the real favorites code: a rename in
    common/favorites.py or common/favoritesCleanup.py fails here. Nothing is read from docstrings."""
    modules = harness.load()
    favorites = modules["common.favorites"]
    cleanup = modules["common.favoritesCleanup"]
    monkeypatch.setattr(favorites, "favorites_table_name", lambda: "favorites")
    monkeypatch.setattr(favorites, "metrics_table_name", lambda: "metrics")
    # constants
    assert COMMON.FAV_COUNTER_SORT_KEY == favorites.COUNTER_SORT_KEY
    assert COMMON.FAV_COUNTER_ATTRIBUTE == favorites.COUNTER_ATTRIBUTE
    assert COMMON.FAV_ASSET_PREFIX == favorites.ASSET_PREFIX
    assert COMMON.FAV_FILE_PREFIX == favorites.FILE_PREFIX
    assert COMMON.FAV_COUNT == favorites.COUNT_ATTRIBUTE
    assert COMMON.FAV_INDEX_NAME == cleanup.INDEX_NAME
    # key builders
    assert COMMON.asset_scope("db1", "a1") == favorites.scope_key("db1", "a1")
    sort_key = favorites.favorite_sort_key("db1", "a1")
    assert sort_key == COMMON.FAV_ASSET_PREFIX + "db1#a1"
    assert favorites.entity_user(sort_key, "alice").startswith(COMMON.FAV_ASSET_PREFIX)
    # the rows and counter an add writes
    items = favorites.build_add_transaction("alice", "db1", "a1", cap=5, added_at="2026-12-01T00:00:00.000Z")
    row = _plain(items[0]["Put"]["Item"])
    assert row[COMMON.FAV_TABLE_PK] == "alice" and row[COMMON.FAV_TABLE_SK] == sort_key
    assert row["databaseId"] == "db1" and row["assetId"] == "a1"
    assert row[COMMON.FAV_INDEX_PK] == COMMON.asset_scope("db1", "a1")
    assert row[RECONCILE.FAV_INDEX_SK] == favorites.entity_user(sort_key, "alice")
    assert set(row) >= {COMMON.FAV_TABLE_PK, COMMON.FAV_TABLE_SK, "databaseId", "assetId", COMMON.FAV_INDEX_PK,
                        RECONCILE.FAV_INDEX_SK}
    counter = items[1]["Update"]
    assert _plain(counter["Key"]) == {COMMON.FAV_TABLE_PK: "alice", COMMON.FAV_TABLE_SK: COMMON.FAV_COUNTER_SORT_KEY}
    assert list(counter["ExpressionAttributeNames"].values()) == [COMMON.FAV_COUNTER_ATTRIBUTE]
    asset_update = items[2]["Update"]
    assert _plain(asset_update["Key"]) == {"pk": "A#db1#a1", "sk": COMMON.ASSET_SORT_KEY}
    assert list(asset_update["ExpressionAttributeNames"].values()) == [COMMON.FAV_COUNT]


def test_the_favorites_index_names_match_the_storage_stack():
    source = (REPO_ROOT / "infra" / "lib" / "nestedStacks" / "storage" / "storageBuilder-nestedStack.ts").read_text()
    assert f'USER_FAVORITES_BY_ENTITY_INDEX = "{COMMON.FAV_INDEX_NAME}"' in source
    assert f'partitionKey: {{ name: "{COMMON.FAV_INDEX_PK}"' in source
    assert f'sortKey: {{ name: "{RECONCILE.FAV_INDEX_SK}"' in source


def test_the_test_fixture_writes_favorites_the_way_the_api_does(world, monkeypatch):
    modules = harness.load()
    favorites = modules["common.favorites"]
    monkeypatch.setattr(favorites, "favorites_table_name", lambda: "favorites")
    monkeypatch.setattr(favorites, "metrics_table_name", lambda: "metrics")
    row = _plain(favorites.build_add_transaction("alice", "db1", "a1", cap=5)[0]["Put"]["Item"])
    world.favorite("alice", "db1", "a1")
    stored = world.ddb.get_item(TableName="favorites", Key={"userId": {"S": "alice"}, "fav": {"S": "A#db1#a1"}})["Item"]
    assert set(stored) == set(row) - {"addedAt", "entityType"}


def test_rollups_keep_the_totals_of_a_permanently_deleted_asset_as_history(world, capsys):
    """An asset counted 5 uploads and 3 downloads into its database, then was permanently deleted (its rows are
    gone): the database totals keep those counts, and neither roll-up repair lowers them."""
    world.asset("db1", "live")
    world.asset_metrics("db1", "live", ulCount=2, dlCount=1, dlFileCount=1)
    world.database_metrics("db1", ulCount=7, dlCount=4, dlFileCount=4)
    for command in ("database-rollups", "download-rollups"):
        code, lines = world.reconcile(capsys, command, *APPLY, "--fix-rollups", "--skip-queue-check") \
            if command == "download-rollups" else world.reconcile(capsys, command, *APPLY, "--skip-queue-check")
        assert code == 0 and lines[-1]["history-kept"] > 0 and lines[-1]["fixed"] == 0
    assert (world.num("D#db1", "#D", "ulCount"), world.num("D#db1", "#D", "dlCount")) == (7, 4)


def test_orphan_file_rows_expect_a_live_redirect_marker_and_remove_an_expired_one(world, capsys):
    """A moved file leaves a marker (movedTo, expiresAt) at its old path: live is expected, expired is an orphan
    that is deleted only with --apply --delete-orphans, and the row the marker points to is untouched."""
    import time
    _file_world(world)
    world.metrics_row("A#db1#live", "F#/old-live.glb", movedTo="F#/here.glb", movedAt="2026-12-29T00:00:00.000Z",
                      expiresAt=int(time.time()) + 3600)
    world.metrics_row("A#db1#live", "F#/old-expired.glb", movedTo="F#/here.glb", movedAt="2026-12-27T00:00:00.000Z",
                      expiresAt=int(time.time()) - 3600)
    before = world.snapshot()
    code, lines = world.reconcile(capsys, "orphan-file-rows", "--buckets-table", "buckets")
    assert code == 0 and world.snapshot() == before
    assert lines[-1]["redirect-markers-live"] == 1 and lines[-1]["redirect-markers-expired"] == 1
    assert lines[-1]["orphan-file-rows"] == 1  # only /moved.glb: a marker is never counted as a missing file
    code, lines = world.reconcile(capsys, "orphan-file-rows", "--buckets-table", "buckets", *APPLY,
                                  "--delete-orphans")
    assert code == 0 and lines[-1]["redirect-markers-deleted"] == 1
    assert world.get("A#db1#live", "F#/old-expired.glb") is None
    assert world.get("A#db1#live", "F#/old-live.glb") and world.get("A#db1#live", "F#/here.glb")


# ---------------------------------------------------------------------------
# index-backfill (L9-D2): counters recorded before the upgrade reach the search indexes
# ---------------------------------------------------------------------------

SYNC_HANDLER = "handlers.usageMetrics.usageMetricsIndexSync.lambda_handler"


class _Payload:
    def __init__(self, body):
        self._body = json.dumps(body).encode("utf-8")

    def read(self):
        return self._body


class _FakeLambda:
    """Stands for the deployment's index sync function: records every invocation, can fail some rows once."""

    def __init__(self, functions=None, fail_once=()):
        self.functions = functions if functions is not None else [
            {"FunctionName": "vams-sync", "Handler": SYNC_HANDLER}, {"FunctionName": "other", "Handler": "x.y"}]
        self.fail_once = set(fail_once)
        self.calls = []
        self.lock = threading.Lock()

    def get_paginator(self, name):
        assert name == "list_functions"
        outer = self

        class _Pager:
            def paginate(self):
                return [{"Functions": outer.functions}]

        return _Pager()

    def invoke(self, FunctionName, InvocationType, Payload):
        records = json.loads(Payload)["Records"]
        with self.lock:
            self.calls.append((FunctionName, InvocationType, records))
            failed = [r["dynamodb"]["SequenceNumber"] for r in records
                      if r["dynamodb"]["Keys"]["sk"]["S"] in self.fail_once]
            self.fail_once -= {r["dynamodb"]["Keys"]["sk"]["S"] for r in records}
        return {"Payload": _Payload({"batchItemFailures": [{"itemIdentifier": s} for s in failed]})}

    def rows(self):
        return sorted((r["dynamodb"]["Keys"]["pk"]["S"], r["dynamodb"]["Keys"]["sk"]["S"])
                      for _, _, records in self.calls for r in records)


class _SessionWithLambda:
    def __init__(self, session, fake):
        self._session, self._fake = session, fake

    def client(self, name, *args, **kwargs):
        return self._fake if name == "lambda" else self._session.client(name, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._session, name)


def _backfill_world(world):
    world.asset_metrics("db1", "a1", dlCount=3)
    world.asset_metrics("db1", "a2", favCount=1)
    world.file_metrics("db1", "a1", "/x.glb", dlCount=2)
    world.metrics_row("A#db1#a1", "F#sha256:" + "ab" * 32, dlCount=1)  # keyed by a hash: no document
    world.metrics_row("A#db1#a1", "F#/moved.glb", movedTo="F#/x.glb")  # a redirect marker: no counters
    world.database_metrics("db1", favCount=1)  # a database row: no document


def _index_backfill(world, capsys, fake, *arguments):
    args = RECONCILE.build_parser().parse_args(
        ["index-backfill", "--assets-table", "assets", "--metrics-table", "metrics",
         "--checkpoint-file", str(world.tmp / "index-backfill-checkpoint.json"), *FAST, *arguments])
    code = RECONCILE.run(args, session=_SessionWithLambda(world.session, fake), sleep=lambda _seconds: None)
    return code, _json_lines(capsys)


def test_index_backfill_dry_run_counts_the_rows_and_invokes_nothing(world, capsys):
    _backfill_world(world)
    fake = _FakeLambda()
    before = world.snapshot()
    code, lines = _index_backfill(world, capsys, fake)
    assert code == 0 and fake.calls == [] and world.snapshot() == before
    assert lines[-1]["rows-to-index"] == 3 and lines[-1]["rows-sent"] == 0 and lines[-1]["mode"] == "dry-run"


def test_index_backfill_apply_sends_every_asset_and_path_keyed_file_row_as_a_stream_record(world, capsys):
    _backfill_world(world)
    fake = _FakeLambda()
    code, lines = _index_backfill(world, capsys, fake, *APPLY)
    assert code == 0 and lines[-1]["rows-sent"] == 3 and lines[-1]["rows-failed"] == 0
    assert fake.rows() == [("A#db1#a1", "#A"), ("A#db1#a1", "F#/x.glb"), ("A#db1#a2", "#A")]
    assert {name for name, _, _ in fake.calls} == {"vams-sync"} and {kind for _, kind, _ in fake.calls} == {"RequestResponse"}
    record = next(r for _, _, records in fake.calls for r in records if r["dynamodb"]["Keys"]["sk"]["S"] == "F#/x.glb")
    assert record["eventName"] == "MODIFY"
    assert record["dynamodb"]["NewImage"]["dlCount"] == {"N": "2"}
    assert record["dynamodb"]["SequenceNumber"].startswith("backfill-")


def test_index_backfill_pages_the_invocations(world, capsys):
    for number in range(7):
        world.asset_metrics("db1", f"a{number}", dlCount=1)
    fake = _FakeLambda()
    code, lines = _index_backfill(world, capsys, fake, *APPLY, "--invoke-batch", "3", "--segments", "1")
    assert code == 0 and lines[-1]["rows-sent"] == 7
    assert sorted(len(records) for _, _, records in fake.calls) == [1, 3, 3]


def test_index_backfill_retries_the_rows_the_function_reports_as_failed(world, capsys):
    _backfill_world(world)
    fake = _FakeLambda(fail_once={"F#/x.glb"})
    code, lines = _index_backfill(world, capsys, fake, *APPLY)
    assert code == 0 and lines[-1]["rows-sent"] == 3 and lines[-1]["rows-failed"] == 0
    assert fake.rows().count(("A#db1#a1", "F#/x.glb")) == 2


def test_index_backfill_a_row_that_keeps_failing_is_reported_and_the_exit_code_says_so(world, capsys):
    _backfill_world(world)

    class _Always(_FakeLambda):
        def invoke(self, FunctionName, InvocationType, Payload):
            records = json.loads(Payload)["Records"]
            self.calls.append((FunctionName, InvocationType, records))
            return {"Payload": _Payload({"batchItemFailures": [
                {"itemIdentifier": r["dynamodb"]["SequenceNumber"]} for r in records]})}

    code, lines = _index_backfill(world, capsys, _Always(), *APPLY)
    assert code != 0 and lines[-1]["rows-failed"] == 3 and lines[-1]["rows-sent"] == 0


def test_index_backfill_is_repeatable_and_writes_nothing_to_the_tables(world, capsys):
    _backfill_world(world)
    before = world.snapshot()
    first, second = _FakeLambda(), _FakeLambda()
    _index_backfill(world, capsys, first, *APPLY)
    _index_backfill(world, capsys, second, *APPLY)
    assert first.rows() == second.rows() and world.snapshot() == before


def test_index_backfill_needs_exactly_one_sync_function_or_a_name(world, capsys):
    _backfill_world(world)
    none = _FakeLambda(functions=[{"FunctionName": "other", "Handler": "x.y"}])
    code, _ = _index_backfill(world, capsys, none, *APPLY)
    assert code == 2 and none.calls == []
    two = _FakeLambda(functions=[{"FunctionName": "a", "Handler": SYNC_HANDLER},
                                 {"FunctionName": "b", "Handler": SYNC_HANDLER}])
    code, _ = _index_backfill(world, capsys, two, *APPLY)
    assert code == 2 and two.calls == []
    code, _ = _index_backfill(world, capsys, two, *APPLY, "--sync-function", "b")
    assert code == 0 and {name for name, _, _ in two.calls} == {"b"}


def test_index_backfill_is_not_part_of_all(world, capsys):
    _backfill_world(world)
    assert "index-backfill" not in RECONCILE.COMMANDS
