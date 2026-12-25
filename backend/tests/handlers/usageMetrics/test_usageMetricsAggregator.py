# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The usage metrics aggregator: one ADD per key per batch, roll-ups, last-actor ordering, retries,
partial failures and idempotency inside a batch."""

import json
import os
import threading
from types import SimpleNamespace
from unittest.mock import patch

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from backend.tests import usageMetricsHarness  # noqa: E402

agg = usageMetricsHarness.load()["handlers.usageMetrics.usageMetricsAggregator"]

TABLE = "usageMetricsStorageTable"
CONTEXT = SimpleNamespace(get_remaining_time_in_millis=lambda: 120000)


def _event(event_id, metric="dl", db="db1", asset="ast1", user="u1", time="2026-12-25T10:00:00.000Z",
           delta=1, paths=None, file_count=None):
    body = {"eventId": event_id, "metricId": metric, "time": time, "userId": user,
            "delta": delta, "databaseId": db, "assetId": asset}
    if paths is not None:
        body["filePaths"] = paths
    if file_count is not None:
        body["fileCount"] = file_count
    return body


def _record(record_id, *events):
    return {"messageId": record_id, "body": json.dumps({"version": 1, "events": list(events)})}


def _batch(*records):
    return {"Records": list(records)}


@pytest.fixture
def table(monkeypatch):
    with mock_aws():
        client = boto3.client("dynamodb", region_name="us-east-1")
        # The module's client was built at import, before moto was active: swap in one built inside.
        monkeypatch.setattr(agg, "dynamodb", client)
        client.create_table(
            TableName=TABLE,
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"},
                                  {"AttributeName": "sk", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST")
        yield boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE)


def _item(table, pk, sk):
    return table.get_item(Key={"pk": pk, "sk": sk}).get("Item")


def _call(*records):
    return agg.lambda_handler(_batch(*records), CONTEXT)


@pytest.mark.unit
class TestCounters:
    def test_a_download_writes_file_asset_and_database_rows(self, table):
        result = _call(_record("m1", _event("e1", paths=["/a.glb", "/b.glb"])))
        assert result == {"batchItemFailures": []}
        asset = _item(table, "A#db1#ast1", "#A")
        assert asset["dlCount"] == 1 and asset["dlFileCount"] == 2
        assert asset["lastDlAt"] == "2026-12-25T10:00:00.000Z" and asset["lastDlBy"] == "u1"
        database = _item(table, "D#db1", "#D")
        assert database["dlCount"] == 1 and database["dlFileCount"] == 2
        for path in ("/a.glb", "/b.glb"):
            row = _item(table, "A#db1#ast1", f"F#{path}")
            assert row["dlCount"] == 1 and row["lastDlBy"] == "u1"

    def test_counts_are_summed_across_events_and_records_in_one_batch(self, table):
        _call(_record("m1", _event("e1", paths=["/a.glb"]), _event("e2", paths=["/a.glb"], user="u2")),
              _record("m2", _event("e3", asset="ast2", paths=["/c.glb"])))
        assert _item(table, "A#db1#ast1", "#A")["dlCount"] == 2
        assert _item(table, "A#db1#ast1", "F#/a.glb")["dlCount"] == 2
        assert _item(table, "D#db1", "#D")["dlCount"] == 3
        assert _item(table, "D#db1", "#D")["dlFileCount"] == 3

    def test_a_duplicate_event_id_in_one_batch_counts_once(self, table):
        _call(_record("m1", _event("same")), _record("m2", _event("same")))
        assert _item(table, "A#db1#ast1", "#A")["dlCount"] == 1

    def test_an_explicit_file_count_beyond_the_list_feeds_the_roll_up_only(self, table):
        _call(_record("m1", _event("e1", paths=["/a.glb"], file_count=40)))
        assert _item(table, "A#db1#ast1", "#A")["dlFileCount"] == 40
        assert _item(table, "A#db1#ast1", "F#/a.glb")["dlCount"] == 1

    def test_a_continuation_chunk_with_delta_zero_adds_files_not_an_action(self, table):
        _call(_record("m1", _event("e1", paths=["/a.glb"], file_count=2)),
              _record("m2", _event("e2", paths=["/b.glb"], delta=0)))
        asset = _item(table, "A#db1#ast1", "#A")
        assert asset["dlCount"] == 1 and asset["dlFileCount"] == 2
        assert _item(table, "A#db1#ast1", "F#/b.glb")["dlCount"] == 1

    def test_viewer_downloads_use_their_own_attributes(self, table):
        _call(_record("m1", _event("e1", metric="dlViewer", paths=["/t1", "/t2"])))
        asset = _item(table, "A#db1#ast1", "#A")
        assert asset["dlViewerCount"] == 1 and asset["dlViewerFileCount"] == 2
        assert "dlCount" not in asset
        assert _item(table, "A#db1#ast1", "F#/t1")["dlViewerCount"] == 1

    def test_uploads_and_workflow_runs_have_no_file_rows(self, table):
        _call(_record("m1", _event("e1", metric="ul", paths=["/x"]), _event("e2", metric="wf", user="u2")))
        asset = _item(table, "A#db1#ast1", "#A")
        assert asset["ulCount"] == 1 and asset["lastUlBy"] == "u1"
        assert asset["wfCount"] == 1 and asset["lastWfAt"] and "lastWfBy" not in asset
        assert _item(table, "A#db1#ast1", "F#/x") is None

    def test_the_file_rows_of_one_event_are_capped(self, table):
        with patch.object(agg, "MAX_FILE_ROWS_PER_EVENT", 2):
            _call(_record("m1", _event("e1", paths=["/a", "/b", "/c"])))
        assert _item(table, "A#db1#ast1", "F#/a") and _item(table, "A#db1#ast1", "F#/b")
        assert _item(table, "A#db1#ast1", "F#/c") is None
        assert _item(table, "A#db1#ast1", "#A")["dlFileCount"] == 3

    def test_an_unknown_or_direct_metric_is_skipped_without_a_retry(self, table):
        result = _call(_record("m1", _event("e1", metric="view"), _event("e2", metric="fav")))
        assert result == {"batchItemFailures": []}
        assert table.scan()["Items"] == []

    def test_the_database_row_takes_one_add_per_batch(self, table):
        calls = []
        real = agg.dynamodb.update_item

        def spy(**kwargs):
            calls.append((kwargs["Key"]["pk"]["S"], kwargs["Key"]["sk"]["S"], "ADD" in kwargs["UpdateExpression"]))
            return real(**kwargs)

        records = [_record(f"m{i}", _event(f"e{i}", asset=f"asset{i % 5:02d}")) for i in range(200)]
        with patch.object(agg.dynamodb, "update_item", side_effect=spy):
            _call(*records)
        adds_on_database = [c for c in calls if c[0] == "D#db1" and c[2]]
        assert len(adds_on_database) == 1
        assert _item(table, "D#db1", "#D")["dlCount"] == 200
        assert len([c for c in calls if c[1] == "#A" and c[2]]) == 5


@pytest.mark.unit
class TestLastActor:
    def test_an_older_batch_does_not_move_last_backwards(self, table):
        _call(_record("m1", _event("e1", time="2026-12-25T10:05:00.000Z", user="newer")))
        _call(_record("m2", _event("e2", time="2026-12-25T10:00:00.000Z", user="older")))
        asset = _item(table, "A#db1#ast1", "#A")
        assert asset["dlCount"] == 2
        assert asset["lastDlBy"] == "newer" and asset["lastDlAt"] == "2026-12-25T10:05:00.000Z"

    def test_the_newest_event_of_a_batch_wins(self, table):
        _call(_record("m1", _event("e1", time="2026-12-25T10:00:00.000Z", user="first"),
                      _event("e2", time="2026-12-25T10:09:00.000Z", user="last"),
                      _event("e3", time="2026-12-25T10:03:00.000Z", user="middle")))
        assert _item(table, "A#db1#ast1", "#A")["lastDlBy"] == "last"

    def test_a_newer_batch_replaces_last(self, table):
        _call(_record("m1", _event("e1", time="2026-12-25T10:00:00.000Z", user="old")))
        _call(_record("m2", _event("e2", time="2026-12-25T10:01:00.000Z", user="new")))
        assert _item(table, "A#db1#ast1", "#A")["lastDlBy"] == "new"

    def test_each_metric_keeps_its_own_last(self, table):
        _call(_record("m1", _event("e1", metric="dl", time="2026-12-25T10:00:00.000Z", user="d"),
                      _event("e2", metric="ul", time="2026-12-25T09:00:00.000Z", user="up")))
        asset = _item(table, "A#db1#ast1", "#A")
        assert (asset["lastDlBy"], asset["lastUlBy"]) == ("d", "up")


@pytest.mark.unit
class TestConcurrentUpdates:
    def test_concurrent_batches_on_one_key_lose_no_count(self, table):
        errors = []

        def run(index):
            try:
                _call(*[_record(f"m{index}-{i}", _event(f"e{index}-{i}", paths=["/hot.glb"])) for i in range(10)])
            except Exception as error:  # pragma: no cover - surfaced below
                errors.append(error)

        threads = [threading.Thread(target=run, args=(n,)) for n in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert errors == []
        assert _item(table, "A#db1#ast1", "#A")["dlCount"] == 80
        assert _item(table, "A#db1#ast1", "F#/hot.glb")["dlCount"] == 80
        assert _item(table, "D#db1", "#D")["dlCount"] == 80


@pytest.mark.unit
class TestFailures:
    def test_an_invalid_record_is_reported_and_the_rest_applied(self, table):
        bad = {"messageId": "bad", "body": "{not json"}
        wrong_shape = {"messageId": "shape", "body": json.dumps({"version": 1, "events": [{"metricId": "dl"}]})}
        result = _call(bad, wrong_shape, _record("good", _event("e1")))
        ids = sorted(f["itemIdentifier"] for f in result["batchItemFailures"])
        assert ids == ["bad", "shape"]
        assert _item(table, "A#db1#ast1", "#A")["dlCount"] == 1

    def test_a_failed_key_fails_only_the_records_that_touched_it(self, table):
        real = agg.dynamodb.update_item

        def flaky(**kwargs):
            if kwargs["Key"]["pk"]["S"] == "A#db1#bad-asset":
                raise ClientError({"Error": {"Code": "ProvisionedThroughputExceededException",
                                             "Message": "slow down"}}, "UpdateItem")
            return real(**kwargs)

        with patch.object(agg.dynamodb, "update_item", side_effect=flaky):
            result = _call(_record("ok", _event("e1", asset="good-asset")),
                           _record("bad", _event("e2", asset="bad-asset")))
        assert result["batchItemFailures"] == [{"itemIdentifier": "bad"}]
        assert _item(table, "A#db1#good-asset", "#A")["dlCount"] == 1

    def test_a_retried_record_counts_again_as_documented(self, table):
        record = _record("m1", _event("e1"))
        _call(record)
        _call(record)
        assert _item(table, "A#db1#ast1", "#A")["dlCount"] == 2

    def test_a_batch_past_its_deadline_fails_its_unwritten_records(self, table):
        with patch.object(agg, "_deadline", return_value=0):
            result = _call(_record("m1", _event("e1")))
        assert result["batchItemFailures"] == [{"itemIdentifier": "m1"}]

    def test_the_failure_log_names_no_error_text(self, table):
        def boom(**kwargs):
            raise RuntimeError("arn:aws:dynamodb:us-east-1:123456789012:table/secret")

        with patch.object(agg.dynamodb, "update_item", side_effect=boom), \
                patch.object(agg.logger, "warning") as warning:
            _call(_record("m1", _event("e1")))
        text = " ".join(str(c.args[0]) for c in warning.call_args_list)
        assert "secret" not in text and "123456789012" not in text

    def test_an_empty_batch_is_a_no_op(self, table):
        assert agg.lambda_handler({"Records": []}, CONTEXT) == {"batchItemFailures": []}
        assert agg.lambda_handler({}, CONTEXT) == {"batchItemFailures": []}
