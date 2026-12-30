# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The usage metrics aggregator: one ADD per key per batch, roll-ups, last-actor ordering, retries,
partial failures and idempotency inside a batch."""

import json
import os
from types import SimpleNamespace
from unittest.mock import patch

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from datetime import datetime, timedelta, timezone  # noqa: E402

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
        assert calls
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
class TestRepeatedBatchesOnOneKey:
    """Atomicity itself is DynamoDB's (one `ADD` per key); moto is not thread safe, so batches are
    applied one after another here, each writing the same hot keys, and no count may be lost."""

    def test_many_batches_on_one_key_lose_no_count(self, table):
        for index in range(8):
            _call(*[_record(f"m{index}-{i}", _event(f"e{index}-{i}", paths=["/hot.glb"])) for i in range(10)])
        assert _item(table, "A#db1#ast1", "#A")["dlCount"] == 80
        assert _item(table, "A#db1#ast1", "F#/hot.glb")["dlCount"] == 80
        assert _item(table, "D#db1", "#D")["dlCount"] == 80


def _client_error(code="ProvisionedThroughputExceededException"):
    return ClientError({"Error": {"Code": code, "Message": "slow down"}}, "UpdateItem")


def _failing(real, fail_when, times):
    """An update_item that fails the first `times` calls for which fail_when(kwargs) is true."""
    state = {"left": times}

    def call(**kwargs):
        if state["left"] > 0 and fail_when(kwargs):
            state["left"] -= 1
            raise _client_error()
        return real(**kwargs)

    return call


@pytest.mark.unit
class TestRedeliveryDoesNotCountTwice:
    """D5: a record redelivered after a partial failure must not count again what already succeeded."""

    def test_a_failed_file_row_never_recounts_the_asset_or_the_database(self, table):
        record = _record("m1", _event("e1", paths=["/a.glb"]))
        is_file = lambda kw: kw["Key"]["sk"]["S"].startswith("F#")  # noqa: E731
        with patch.object(agg.dynamodb, "update_item", side_effect=_failing(agg.dynamodb.update_item, is_file, 99)):
            result = _call(record)
        # The record is not failed, so SQS does not redeliver it: the asset and the database count
        # once and only the file row is lost.
        assert result == {"batchItemFailures": []}
        assert _item(table, "A#db1#ast1", "#A")["dlCount"] == 1
        assert _item(table, "D#db1", "#D")["dlCount"] == 1
        assert _item(table, "A#db1#ast1", "F#/a.glb") is None

    def test_a_failed_asset_row_writes_nothing_of_its_record_and_the_retry_counts_once(self, table):
        record = _record("m1", _event("e1", paths=["/a.glb"]))
        is_asset = lambda kw: kw["Key"]["sk"]["S"] == "#A"  # noqa: E731
        with patch.object(agg.dynamodb, "update_item", side_effect=_failing(agg.dynamodb.update_item, is_asset, 1)):
            first = _call(record)
        assert first == {"batchItemFailures": [{"itemIdentifier": "m1"}]}
        assert table.scan()["Items"] == []
        assert _call(record) == {"batchItemFailures": []}
        assert _item(table, "A#db1#ast1", "#A")["dlCount"] == 1
        assert _item(table, "D#db1", "#D")["dlCount"] == 1
        assert _item(table, "A#db1#ast1", "F#/a.glb")["dlCount"] == 1

    def test_the_database_row_is_retried_in_the_invocation_before_its_records_fail(self, table):
        is_database = lambda kw: kw["Key"]["pk"]["S"].startswith("D#")  # noqa: E731
        with patch.object(agg, "DATABASE_RETRY_SLEEP_SECONDS", 0), \
                patch.object(agg.dynamodb, "update_item",
                             side_effect=_failing(agg.dynamodb.update_item, is_database, 2)):
            result = _call(_record("m1", _event("e1")))
        assert result == {"batchItemFailures": []}
        assert _item(table, "A#db1#ast1", "#A")["dlCount"] == 1
        assert _item(table, "D#db1", "#D")["dlCount"] == 1

    def test_a_good_record_in_the_same_batch_as_a_failed_asset_is_applied_once(self, table):
        good = _record("good", _event("e1", asset="good-asset"))
        bad = _record("bad", _event("e2", asset="bad-asset"))
        is_bad = lambda kw: kw["Key"]["pk"]["S"] == "A#db1#bad-asset"  # noqa: E731
        with patch.object(agg.dynamodb, "update_item", side_effect=_failing(agg.dynamodb.update_item, is_bad, 99)):
            result = _call(good, bad)
        assert result == {"batchItemFailures": [{"itemIdentifier": "bad"}]}
        # The database counts the good record only: the failed record's share is withheld, so its
        # redelivery adds it once.
        assert _item(table, "D#db1", "#D")["dlCount"] == 1
        assert _call(bad) == {"batchItemFailures": []}
        assert _item(table, "D#db1", "#D")["dlCount"] == 2
        assert _item(table, "A#db1#bad-asset", "#A")["dlCount"] == 1

    @staticmethod
    def _late_batch(real, last_only_error):
        """The combined write loses its condition (a late batch); the last-only writes then fail."""
        def call(**kwargs):
            if "ConditionExpression" in kwargs and "ADD" in kwargs["UpdateExpression"]:
                raise _client_error("ConditionalCheckFailedException")
            if "ConditionExpression" in kwargs:
                raise last_only_error
            return real(**kwargs)
        return call

    def test_a_failed_last_actor_write_does_not_fail_the_record(self, table):
        call = self._late_batch(agg.dynamodb.update_item, _client_error())
        with patch.object(agg.dynamodb, "update_item", side_effect=call):
            result = _call(_record("m1", _event("e1")))
        assert result == {"batchItemFailures": []}
        assert _item(table, "A#db1#ast1", "#A")["dlCount"] == 1

    def test_a_non_client_error_in_the_last_actor_write_does_not_fail_the_record(self, table):
        call = self._late_batch(agg.dynamodb.update_item, RuntimeError("connection reset"))
        with patch.object(agg.dynamodb, "update_item", side_effect=call):
            result = _call(_record("m1", _event("e1")))
        assert result == {"batchItemFailures": []}
        assert _item(table, "A#db1#ast1", "#A")["dlCount"] == 1
        assert _item(table, "D#db1", "#D")["dlCount"] == 1

    def test_a_failed_combined_write_fails_the_record_and_wrote_nothing(self, table):
        is_combined = lambda kw: "ConditionExpression" in kw and "ADD" in kw["UpdateExpression"]  # noqa: E731
        with patch.object(agg.dynamodb, "update_item", side_effect=_failing(agg.dynamodb.update_item, is_combined, 99)):
            result = _call(_record("m1", _event("e1")))
        assert result == {"batchItemFailures": [{"itemIdentifier": "m1"}]}
        assert _item(table, "A#db1#ast1", "#A") is None
        assert _call(_record("m1", _event("e1"))) == {"batchItemFailures": []}
        assert _item(table, "A#db1#ast1", "#A")["dlCount"] == 1


@pytest.mark.unit
class TestCallsPerKey:
    """Perf D1: a key costs one UpdateItem in the usual case."""

    def test_each_file_key_takes_one_call_for_counter_and_last_actor(self, table):
        calls = []
        real = agg.dynamodb.update_item

        def spy(**kwargs):
            calls.append(kwargs["UpdateExpression"])
            return real(**kwargs)

        paths = [f"/f{i}.glb" for i in range(10)]
        with patch.object(agg.dynamodb, "update_item", side_effect=spy):
            _call(*[_record(f"m{i}", _event(f"e{i}", paths=paths)) for i in range(20)])
        # 1 asset + 1 database + 10 file keys, one call each.
        assert len(calls) == 12
        assert all("ADD" in c and "SET" in c for c in calls)

    def test_a_late_batch_still_counts_but_does_not_move_last_backwards(self, table):
        _call(_record("m1", _event("e1", time="2026-12-25T10:05:00.000Z", user="newer")))
        _call(_record("m2", _event("e2", time="2026-12-25T10:00:00.000Z", user="older")))
        asset = _item(table, "A#db1#ast1", "#A")
        assert asset["dlCount"] == 2
        assert asset["lastDlBy"] == "newer"


@pytest.mark.unit
class TestEventTimes:
    def test_a_far_future_time_does_not_pin_the_last_actor(self, table):
        _call(_record("m1", _event("e1", time="2999-01-01T00:00:00.000Z", user="rogue")))
        asset = _item(table, "A#db1#ast1", "#A")
        assert asset["lastDlAt"] < "2100-01-01"
        now = datetime.now(timezone.utc)
        assert datetime.fromisoformat(asset["lastDlAt"].replace("Z", "+00:00")) <= now + timedelta(seconds=5)
        # A later honest event replaces it.
        later = (datetime.now(timezone.utc) + timedelta(seconds=30)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        _call(_record("m2", _event("e2", time=later, user="honest")))
        assert _item(table, "A#db1#ast1", "#A")["lastDlBy"] == "honest"

    def test_a_time_within_the_skew_is_kept(self):
        now = datetime(2026, 12, 25, 10, 0, 0, tzinfo=timezone.utc)
        near = "2026-12-25T10:04:00.000Z"
        assert agg.clamp_event_time(near, now) == near
        assert agg.clamp_event_time("2026-12-25T10:06:00.000Z", now) == "2026-12-25T10:00:00.000Z"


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


@pytest.mark.unit
class TestFavoriteRollup:
    def _fav(self, event_id, delta, **kwargs):
        body = _event(event_id, metric="fav", delta=delta, **kwargs)
        body["variant"] = "databaseRollup"
        return body

    def test_the_rollup_event_touches_the_database_row_only(self, table):
        _call(_record("m1", self._fav("e1", 1), self._fav("e2", 1, asset="ast2")))
        assert _item(table, "D#db1", "#D")["favCount"] == 2
        assert _item(table, "A#db1#ast1", "#A") is None and _item(table, "A#db1#ast2", "#A") is None

    def test_adds_and_removes_in_one_batch_net_to_one_write(self, table):
        result = _call(_record("m1", self._fav("e1", 1), self._fav("e2", 1), self._fav("e3", -1)))
        assert result == {"batchItemFailures": []}
        assert _item(table, "D#db1", "#D")["favCount"] == 1

    def test_a_removal_that_reaches_a_row_without_the_favorites_never_goes_negative(self, table):
        # a database created again with a deleted one's id: the old asset's later delete rolls up minus 3
        _call(_record("m1", self._fav("e1", -3)))
        assert _item(table, "D#db1", "#D")["favCount"] == 0
        _call(_record("m2", self._fav("e2", 2)))
        assert _item(table, "D#db1", "#D")["favCount"] == 2
        _call(_record("m3", self._fav("e3", -5)))
        assert _item(table, "D#db1", "#D")["favCount"] == 0

    def test_a_removal_applied_before_its_add_leaves_one_which_is_why_the_sender_delays_removals(self, table):
        # L9-D4 repro with the fakes: the queue can deliver the removal first. The aggregator cannot know the
        # add is still on its way, so the order is kept by delaying the decrement at the sender
        # (common.usageMetrics.ROLLUP_DECREMENT_DELAY_SECONDS, tested in test_usageMetrics.py).
        _call(_record("m1", self._fav("e1", -1)))
        _call(_record("m2", self._fav("e2", 1)))
        assert _item(table, "D#db1", "#D")["favCount"] == 1
        _call(_record("m3", self._fav("e3", 1)))
        _call(_record("m4", self._fav("e4", -1)))
        assert _item(table, "D#db1", "#D")["favCount"] == 1

    def test_a_cleanup_of_far_more_favorites_than_were_counted_stops_at_zero(self, table):
        # A favorites cleanup rolls up minus the rows it removed, in pages. Rows that were written without a
        # counted add (restored or synthetic data, or lost add events) must not leave the database below
        # zero: 3 counted, 20,000 removed in 40 pages and several batches.
        _call(_record("m0", self._fav("e0", 3)))
        for page in range(40):
            _call(_record(f"p{page}", self._fav(f"c{page}", -500)))
            assert _item(table, "D#db1", "#D")["favCount"] >= 0
        assert _item(table, "D#db1", "#D")["favCount"] == 0

    def test_a_failed_floor_does_not_fail_the_record(self, table, monkeypatch):
        real = agg.dynamodb
        calls = []

        class Wrapper:
            def __getattr__(self, name):
                return getattr(real, name)

            def update_item(self, **kwargs):
                calls.append(kwargs.get("ConditionExpression"))
                if kwargs.get("ConditionExpression") == "#c < :zero":
                    raise RuntimeError("down")
                return real.update_item(**kwargs)

        monkeypatch.setattr(agg, "dynamodb", Wrapper())
        assert _call(_record("m1", self._fav("e1", -1))) == {"batchItemFailures": []}
        assert "#c < :zero" in calls

    def test_the_rollup_sets_no_last_time_or_actor(self, table):
        _call(_record("m1", self._fav("e1", 1)))
        row = _item(table, "D#db1", "#D")
        assert "lastFavAt" not in row and "lastFavBy" not in row

    def test_a_favorite_event_without_the_rollup_variant_is_still_not_a_queue_metric(self, table):
        plain = _event("e1", metric="fav", delta=1)
        _call(_record("m1", plain))
        assert _item(table, "D#db1", "#D") is None and _item(table, "A#db1#ast1", "#A") is None
# ---------------------------------------------------------------------------
# Folder-wide file operation messages (the rest of an archive or delete of many file rows)
# ---------------------------------------------------------------------------

life = usageMetricsHarness.load()["common.usageMetricsLifecycle"]


def _file_op_record(record_id, op="delete", cursor=None, prefix="/big/", at="2026-12-28T10:00:00.000Z"):
    return {"messageId": record_id, "body": life.file_op_body(op, "db1", "ast1", prefix, at, cursor)}


def _fill_rows(table, count, folder="/big/"):
    with table.batch_writer() as batch:
        for i in range(count):
            batch.put_item(Item={"pk": "A#db1#ast1", "sk": f"F#{folder}f{i:04d}", "dlCount": 1})


def _count_rows(table, folder="/big/"):
    from boto3.dynamodb.conditions import Key
    return table.query(KeyConditionExpression=Key("pk").eq("A#db1#ast1") & Key("sk").begins_with("F#" + folder),
                       Select="COUNT")["Count"]


@pytest.fixture
def lifecycle_table(table, monkeypatch):
    monkeypatch.setattr(life, "metrics_table", lambda: table)
    return table


@pytest.mark.unit
class TestFileOperationMessages:
    def test_a_delete_message_removes_the_rows_under_the_folder_only(self, lifecycle_table):
        _fill_rows(lifecycle_table, 250)
        _fill_rows(lifecycle_table, 5, "/keep/")
        assert _call(_file_op_record("f1")) == {"batchItemFailures": []}
        assert _count_rows(lifecycle_table) == 0 and _count_rows(lifecycle_table, "/keep/") == 5

    def test_an_archive_message_flags_rows_and_a_rerun_is_harmless(self, lifecycle_table):
        _fill_rows(lifecycle_table, 120)
        for _ in range(2):
            assert _call(_file_op_record("f1", "archive")) == {"batchItemFailures": []}
        row = _item(lifecycle_table, "A#db1#ast1", "F#/big/f0007")
        assert row["archived"] is True and row["dlCount"] == 1

    def test_the_rest_is_queued_with_a_cursor_when_the_time_is_up(self, lifecycle_table, monkeypatch):
        _fill_rows(lifecycle_table, 450)
        queued = []
        monkeypatch.setattr(agg, "send_file_op", lambda *args: queued.append(args) or True)
        monkeypatch.setattr(agg, "_deadline", lambda context: 0)  # already past: one page, then hand over
        assert _call(_file_op_record("f1")) == {"batchItemFailures": []}
        assert len(queued) == 1
        op, db, asset, prefix, at, cursor = queued[0]
        assert (op, db, asset, prefix) == ("delete", "db1", "ast1", "/big/") and cursor.startswith("F#/big/")
        assert 0 < _count_rows(lifecycle_table) < 450

    def test_a_continuation_that_cannot_be_queued_redelivers_the_record(self, lifecycle_table, monkeypatch):
        _fill_rows(lifecycle_table, 450)
        monkeypatch.setattr(agg, "send_file_op", lambda *args: False)
        monkeypatch.setattr(agg, "_deadline", lambda context: 0)
        assert _call(_file_op_record("f1")) == {"batchItemFailures": [{"itemIdentifier": "f1"}]}

    def test_a_failed_page_redelivers_the_record_and_an_invalid_message_is_failed(self, lifecycle_table, monkeypatch):
        monkeypatch.setattr(lifecycle_table, "query", lambda **kw: (_ for _ in ()).throw(RuntimeError("down")))
        bad = {"messageId": "f2", "body": json.dumps({"version": 1, "fileOp": {"op": "explode"}})}
        result = _call(_file_op_record("f1"), bad)
        assert {i["itemIdentifier"] for i in result["batchItemFailures"]} == {"f1", "f2"}

    def test_a_revive_message_clears_the_flag_of_that_path_only(self, lifecycle_table):
        for name in ("a", "b"):
            lifecycle_table.put_item(Item={"pk": "A#db1#ast1", "sk": f"F#/d/{name}", "dlCount": 1,
                                           "archived": True, "archAt": "2026-12-28T09:00:00.000Z"})
        assert _call(_file_op_record("r1", "revive", prefix="/d/a")) == {"batchItemFailures": []}
        assert _item(lifecycle_table, "A#db1#ast1", "F#/d/a")["archived"] is False
        assert _item(lifecycle_table, "A#db1#ast1", "F#/d/b")["archived"] is True
        # an older message after a newer archive changes nothing
        lifecycle_table.update_item(Key={"pk": "A#db1#ast1", "sk": "F#/d/a"},
                                    UpdateExpression="SET archived = :t, archAt = :n",
                                    ExpressionAttributeValues={":t": True, ":n": "2026-12-28T12:00:00.000Z"})
        assert _call(_file_op_record("r2", "revive", prefix="/d/a")) == {"batchItemFailures": []}
        assert _item(lifecycle_table, "A#db1#ast1", "F#/d/a")["archived"] is True

    def test_a_failed_revive_redelivers_the_record(self, lifecycle_table, monkeypatch):
        monkeypatch.setattr(agg, "apply_revive", lambda *a: (_ for _ in ()).throw(RuntimeError("down")))
        assert _call(_file_op_record("r1", "revive", prefix="/d/a")) == {"batchItemFailures": [{"itemIdentifier": "r1"}]}

    def test_events_and_file_operations_in_one_batch_are_both_applied(self, lifecycle_table):
        _fill_rows(lifecycle_table, 30)
        result = _call(_record("m1", _event("e1", paths=["/a.glb"])), _file_op_record("f1"))
        assert result == {"batchItemFailures": []}
        assert _item(lifecycle_table, "A#db1#ast1", "#A")["dlCount"] == 1 and _count_rows(lifecycle_table) == 0


# ---------------------------------------------------------------------------
# Redirect markers: a count queued for the old path of a moved file lands on the new path (#3103 D2)
# ---------------------------------------------------------------------------

def _row(table, path):
    return _item(table, "A#db1#ast1", f"F#{path}")


def _seed_file(table, path, count=3):
    table.put_item(Item={"pk": "A#db1#ast1", "sk": f"F#{path}", "dlCount": count,
                         "lastDlAt": "2026-12-25T09:00:00.000Z", "lastDlBy": "old"})


@pytest.mark.unit
class TestRedirectMarkers:
    def test_a_download_applied_after_the_move_counts_on_the_new_path(self, lifecycle_table):
        _seed_file(lifecycle_table, "/a.bin")
        life.rekey_file_rows("db1", "ast1", [("/a.bin", "/moved/a.bin")])
        assert _call(_record("m1", _event("e1", paths=["/a.bin"]))) == {"batchItemFailures": []}
        assert _row(lifecycle_table, "/moved/a.bin")["dlCount"] == 4
        assert _row(lifecycle_table, "/moved/a.bin")["lastDlBy"] == "u1"
        old = _row(lifecycle_table, "/a.bin")
        assert old["movedTo"] == "F#/moved/a.bin" and "dlCount" not in old
        assert _item(lifecycle_table, "A#db1#ast1", "#A")["dlCount"] == 1

    def test_parallel_downloads_around_a_move_all_end_on_one_row(self, lifecycle_table):
        _seed_file(lifecycle_table, "/p.bin", count=1)
        # five batches applied before the move, the move, then fifteen applied after it
        for i in range(5):
            _call(_record(f"b{i}", _event(f"b{i}", paths=["/p.bin"], time=f"2026-12-25T10:00:0{i}.000Z")))
        life.rekey_file_rows("db1", "ast1", [("/p.bin", "/q.bin")])
        for i in range(15):
            _call(_record(f"a{i}", _event(f"a{i}", paths=["/p.bin"], time=f"2026-12-25T10:01:{i:02d}.000Z")))
        assert _row(lifecycle_table, "/q.bin")["dlCount"] == 21
        assert "dlCount" not in _row(lifecycle_table, "/p.bin")
        assert _item(lifecycle_table, "A#db1#ast1", "#A")["dlCount"] == 20

    def test_a_batch_with_old_and_new_paths_in_one_call(self, lifecycle_table):
        _seed_file(lifecycle_table, "/a.bin")
        life.rekey_file_rows("db1", "ast1", [("/a.bin", "/b.bin")])
        _call(_record("m1", _event("e1", paths=["/a.bin", "/b.bin", "/c.bin"])))
        assert _row(lifecycle_table, "/b.bin")["dlCount"] == 5  # 3 + redirected + direct
        assert _row(lifecycle_table, "/c.bin")["dlCount"] == 1

    def test_a_chain_of_moves_is_followed(self, lifecycle_table):
        _seed_file(lifecycle_table, "/a.bin")
        life.rekey_file_rows("db1", "ast1", [("/a.bin", "/b.bin")])
        life.rekey_file_rows("db1", "ast1", [("/b.bin", "/c.bin")])
        _call(_record("m1", _event("e1", paths=["/a.bin"])))
        assert _row(lifecycle_table, "/c.bin")["dlCount"] == 4
        assert "dlCount" not in _row(lifecycle_table, "/a.bin") and "dlCount" not in _row(lifecycle_table, "/b.bin")

    def test_a_chain_past_the_hop_bound_is_dropped_without_failing_the_record(self, lifecycle_table):
        names = [f"/h{i}.bin" for i in range(agg.MAX_REDIRECT_HOPS + 3)]
        _seed_file(lifecycle_table, names[0])
        for source, destination in zip(names, names[1:]):
            life.rekey_file_rows("db1", "ast1", [(source, destination)])
        assert _call(_record("m1", _event("e1", paths=[names[0]]))) == {"batchItemFailures": []}
        assert _row(lifecycle_table, names[-1])["dlCount"] == 3  # not counted: the chain is too long
        assert _item(lifecycle_table, "A#db1#ast1", "#A")["dlCount"] == 1

    def test_moving_back_clears_the_redirect(self, lifecycle_table):
        _seed_file(lifecycle_table, "/a.bin")
        life.rekey_file_rows("db1", "ast1", [("/a.bin", "/b.bin")])
        life.rekey_file_rows("db1", "ast1", [("/b.bin", "/a.bin")])
        _call(_record("m1", _event("e1", paths=["/a.bin"])))
        assert _row(lifecycle_table, "/a.bin")["dlCount"] == 4 and "movedTo" not in _row(lifecycle_table, "/a.bin")
        # the marker now sits on /b.bin: a count queued for it goes back to /a.bin
        _call(_record("m2", _event("e2", paths=["/b.bin"])))
        assert _row(lifecycle_table, "/a.bin")["dlCount"] == 5

    def test_a_file_without_a_row_at_the_move_gets_its_row_at_the_new_path(self, lifecycle_table):
        life.rekey_file_rows("db1", "ast1", [("/a.bin", "/b.bin")])
        _call(_record("m1", _event("e1", paths=["/a.bin"])))
        assert _row(lifecycle_table, "/b.bin")["dlCount"] == 1
        assert "dlCount" not in _row(lifecycle_table, "/a.bin")

    def test_a_marker_past_its_ttl_that_is_still_stored_still_redirects(self, lifecycle_table):
        _seed_file(lifecycle_table, "/a.bin")
        life.rekey_file_rows("db1", "ast1", [("/a.bin", "/b.bin")])
        lifecycle_table.update_item(Key={"pk": "A#db1#ast1", "sk": "F#/a.bin"}, UpdateExpression="SET expiresAt = :e",
                                    ExpressionAttributeValues={":e": 1})
        _call(_record("m1", _event("e1", paths=["/a.bin"])))
        assert _row(lifecycle_table, "/b.bin")["dlCount"] == 4

    def test_a_marker_that_ttl_removed_lets_a_late_count_create_the_row_it_always_did(self, lifecycle_table):
        _seed_file(lifecycle_table, "/a.bin")
        life.rekey_file_rows("db1", "ast1", [("/a.bin", "/b.bin")])
        lifecycle_table.delete_item(Key={"pk": "A#db1#ast1", "sk": "F#/a.bin"})
        _call(_record("m1", _event("e1", paths=["/a.bin"])))
        assert _row(lifecycle_table, "/a.bin")["dlCount"] == 1  # left for the reconcile tool

    def test_a_late_batch_still_keeps_last_actor_ordering_on_the_target(self, lifecycle_table):
        _seed_file(lifecycle_table, "/a.bin")
        life.rekey_file_rows("db1", "ast1", [("/a.bin", "/b.bin")])
        _call(_record("m1", _event("e1", paths=["/a.bin"], time="2026-12-25T08:00:00.000Z", user="early")))
        target = _row(lifecycle_table, "/b.bin")
        assert target["dlCount"] == 4 and target["lastDlBy"] == "old"  # older than the stored last

    def test_a_failed_redirected_write_fails_the_record_only_through_the_asset_tiers(self, lifecycle_table):
        _seed_file(lifecycle_table, "/a.bin")
        life.rekey_file_rows("db1", "ast1", [("/a.bin", "/b.bin")])
        real = agg.dynamodb.update_item

        def fail_target(**kwargs):
            if kwargs["Key"]["sk"]["S"] == "F#/b.bin":
                raise _client_error()
            return real(**kwargs)

        with patch.object(agg.dynamodb, "update_item", side_effect=fail_target):
            assert _call(_record("m1", _event("e1", paths=["/a.bin"]))) == {"batchItemFailures": []}
        assert _item(lifecycle_table, "A#db1#ast1", "#A")["dlCount"] == 1  # a lost file row never recounts

    def test_a_normal_file_key_still_costs_one_call(self, lifecycle_table):
        real = agg.dynamodb.update_item
        calls = []

        def spy(**kwargs):
            calls.append(kwargs["Key"]["sk"]["S"])
            return real(**kwargs)

        with patch.object(agg.dynamodb, "update_item", side_effect=spy):
            _call(_record("m1", _event("e1", paths=["/a.bin"])))
        assert calls.count("F#/a.bin") == 1
