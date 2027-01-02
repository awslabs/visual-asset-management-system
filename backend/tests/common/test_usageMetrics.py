# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The usage metrics producer helper: table keys, message schema and the best-effort sender."""

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError

from backend.tests import usageMetricsHarness

_MODULES = usageMetricsHarness.load()
usageMetrics = _MODULES["common.usageMetrics"]
_models = _MODULES["models.usageMetrics"]
UsageMetricMessage = _models.UsageMetricMessage
format_event_time = _models.format_event_time
parse_event_time = _models.parse_event_time

QUEUE_URL = "https://sqs.us-east-1.amazonaws.com/123456789012/queue"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("USAGE_METRICS_ENABLED", "true")
    monkeypatch.setenv("USAGE_METRICS_QUEUE_URL", QUEUE_URL)
    monkeypatch.delenv("USAGE_METRICS_MAX_FILE_ROWS_PER_ACTION", raising=False)
    monkeypatch.setattr(usageMetrics, "_sqs_client", None)
    monkeypatch.setattr(usageMetrics, "_queue_url", None)


@pytest.fixture
def sqs():
    client = MagicMock()
    with patch.object(usageMetrics.boto3, "client", return_value=client):
        yield client


@pytest.mark.unit
class TestKeys:
    def test_row_keys(self):
        assert usageMetrics.database_key("db1") == ("D#db1", "#D")
        assert usageMetrics.asset_key("db1", "ast1") == ("A#db1#ast1", "#A")
        assert usageMetrics.file_key("db1", "ast1", "/dir/f.glb") == ("A#db1#ast1", "F#/dir/f.glb")

    def test_a_file_path_gets_one_leading_slash(self):
        assert usageMetrics.file_key("db1", "ast1", "dir/f.glb")[1] == "F#/dir/f.glb"

    def test_a_path_with_two_leading_slashes_is_another_file(self):
        assert usageMetrics.file_key("db1", "ast1", "//x")[1] == "F#//x"

    def test_a_long_path_is_keyed_by_its_hash(self):
        path = "/" + "d" * 1100
        pk, sk = usageMetrics.file_key("db1", "ast1", path)
        assert pk == "A#db1#ast1"
        assert sk.startswith("F#sha256:") and len(sk) == len("F#sha256:") + 64
        assert usageMetrics.file_key("db1", "ast1", path)[1] == sk

    def test_a_path_just_under_the_limit_is_kept(self):
        path = "/" + "d" * 990
        assert usageMetrics.file_key("db1", "ast1", path)[1] == f"F#{path}"


@pytest.mark.unit
class TestMessageSchema:
    def _body(self, **event):
        base = {"eventId": "e1", "metricId": "dl", "time": "2026-12-25T10:00:00Z", "userId": "u1",
                "databaseId": "db1", "assetId": "ast1"}
        base.update(event)
        return {"version": 1, "events": [base]}

    def test_a_valid_message_parses_with_a_canonical_time(self):
        message = UsageMetricMessage.parse_obj(self._body(time="2026-12-25T10:00:00+01:00"))
        assert message.events[0].time == "2026-12-25T09:00:00.000Z"
        assert message.events[0].delta == 1

    @pytest.mark.parametrize("change", [
        {"databaseId": "d"}, {"databaseId": "a b"}, {"assetId": "a/b"}, {"assetId": "a\n"}, {"assetId": "x" * 256},
        {"assetId": "ends with dot."}, {"metricId": "Bad Id"}, {"userId": ""},
        {"delta": -1}, {"time": "yesterday"}, {"filePaths": [""]}, {"filePaths": ["a\x00b"]},
        {"fileCount": -2},
    ])
    def test_a_malformed_event_is_refused(self, change):
        with pytest.raises(ValidationError):
            UsageMetricMessage.parse_obj(self._body(**change))

    @pytest.mark.parametrize("asset_id", ["my asset", "Scan 2026.05, v2's", "ab", "été 01", "x" * 255])
    def test_an_asset_id_any_asset_route_accepts_is_accepted(self, asset_id):
        """An asset id is not a database id: spaces, dots, commas, apostrophes and 255 characters are valid
        asset ids, and their events used to land in the dead-letter queue (found live on a favorites
        roll-up of an asset whose id has a space)."""
        assert UsageMetricMessage.parse_obj(self._body(assetId=asset_id)).events[0].assetId == asset_id

    def test_an_unknown_version_or_empty_event_list_is_refused(self):
        with pytest.raises(ValidationError):
            UsageMetricMessage.parse_obj({"version": 2, "events": self._body()["events"]})
        with pytest.raises(ValidationError):
            UsageMetricMessage.parse_obj({"version": 1, "events": []})

    @pytest.mark.parametrize("value", ["0999-01-01T00:00:00Z", "1999-12-31T23:59:59Z"])
    def test_a_time_before_the_year_2000_is_refused(self, value):
        with pytest.raises(ValueError):
            parse_event_time(value)
        with pytest.raises(ValidationError):
            UsageMetricMessage.parse_obj(self._body(time=value))

    def test_event_times_are_fixed_width_so_they_sort_as_text(self):
        a = format_event_time(datetime(2026, 1, 1, 0, 0, 0, 5000))
        b = format_event_time(datetime(2026, 1, 1, 0, 0, 0, 10000))
        assert len(a) == len(b) == 24 and a < b
        assert parse_event_time("2026-01-01T00:00:00Z") == "2026-01-01T00:00:00.000Z"


@pytest.mark.unit
class TestRecordEvent:
    def test_it_sends_one_message_for_one_action(self, sqs):
        assert usageMetrics.record_event("dl", "db1", "ast1", "u1", file_paths=["/a.glb", "/b.glb"]) is True
        sqs.send_message.assert_called_once()
        kwargs = sqs.send_message.call_args.kwargs
        assert kwargs["QueueUrl"] == QUEUE_URL
        body = json.loads(kwargs["MessageBody"])
        assert body["version"] == 1
        event = body["events"][0]
        assert (event["metricId"], event["delta"], event["fileCount"]) == ("dl", 1, 2)
        assert event["filePaths"] == ["/a.glb", "/b.glb"]
        UsageMetricMessage.parse_obj(body)

    def test_the_sender_makes_one_attempt_with_tight_timeouts(self, sqs):
        usageMetrics.record_event("ul", "db1", "ast1", "u1")
        config = usageMetrics.boto3.client.call_args.kwargs["config"]
        assert (config.connect_timeout, config.read_timeout) == (0.5, 1.0)
        # botocore's max_attempts counts retries, so 0 is one attempt: no retry delays the request path (D4).
        assert config.retries["max_attempts"] == 0
        assert usageMetrics.SEND_CONNECT_TIMEOUT_SECONDS + usageMetrics.SEND_READ_TIMEOUT_SECONDS == 1.5

    def test_it_returns_false_and_sends_nothing_when_the_switch_is_off(self, sqs, monkeypatch):
        monkeypatch.setenv("USAGE_METRICS_ENABLED", "false")
        assert usageMetrics.record_event("dl", "db1", "ast1", "u1") is False
        sqs.send_message.assert_not_called()

    @pytest.mark.parametrize("metric_id", ["fav", "view", "", None])
    def test_a_direct_or_unknown_metric_is_not_queued(self, sqs, metric_id):
        assert usageMetrics.record_event(metric_id, "db1", "ast1", "u1") is False
        sqs.send_message.assert_not_called()

    @pytest.mark.parametrize("args", [("", "ast1", "u1"), ("db1", "", "u1"), ("db1", "ast1", "")])
    def test_a_missing_entity_or_user_sends_nothing(self, sqs, args):
        assert usageMetrics.record_event("dl", *args) is False
        sqs.send_message.assert_not_called()

    def test_a_failed_send_never_raises(self, sqs):
        sqs.send_message.side_effect = RuntimeError("queue arn:aws:sqs:us-east-1:123456789012:q is gone")
        assert usageMetrics.record_event("dl", "db1", "ast1", "u1") is False

    def test_a_failed_client_build_or_queue_lookup_never_raises(self, monkeypatch):
        with patch.object(usageMetrics.boto3, "client", side_effect=RuntimeError("no region")):
            assert usageMetrics.record_event("dl", "db1", "ast1", "u1") is False
        monkeypatch.delenv("USAGE_METRICS_QUEUE_URL")
        with patch.object(usageMetrics, "get_resource_name", side_effect=RuntimeError("ssm down")), \
                patch.object(usageMetrics.boto3, "client", return_value=MagicMock()):
            assert usageMetrics.record_event("dl", "db1", "ast1", "u1") is False

    def test_the_failure_log_line_names_no_error_text(self, sqs):
        sqs.send_message.side_effect = RuntimeError("arn:aws:sqs:us-east-1:123456789012:secret-queue")
        with patch.object(usageMetrics.logger, "warning") as warning:
            usageMetrics.record_event("dl", "db1", "ast1", "u1")
        text = " ".join(str(call.args[0]) for call in warning.call_args_list)
        assert "secret-queue" not in text and "123456789012" not in text

    def test_a_file_list_past_the_row_cap_keeps_the_true_count(self, sqs, monkeypatch):
        monkeypatch.setenv("USAGE_METRICS_MAX_FILE_ROWS_PER_ACTION", "3")
        paths = [f"/f{i}.bin" for i in range(10)]
        assert usageMetrics.record_event("dl", "db1", "ast1", "u1", file_paths=paths) is True
        event = json.loads(sqs.send_message.call_args.kwargs["MessageBody"])["events"][0]
        assert event["filePaths"] == paths[:3] and event["fileCount"] == 10

    def test_a_long_file_list_is_split_with_the_counts_in_a_message_of_their_own(self, sqs, monkeypatch):
        monkeypatch.setattr(usageMetrics, "MAX_MESSAGE_BYTES", 100)
        paths = [f"/dir/file-{i:03d}.bin" for i in range(20)]
        assert usageMetrics.record_event("dl", "db1", "ast1", "u1", file_paths=paths) is True
        events = [json.loads(c.kwargs["MessageBody"])["events"][0] for c in sqs.send_message.call_args_list]
        assert len(events) > 2
        # The first message holds the action and the true file total and no paths, so the count never
        # depends on the size of the list (D3); the others hold paths and no action.
        assert (events[0]["delta"], events[0]["fileCount"]) == (1, 20)
        assert "filePaths" not in events[0]
        assert [e["delta"] for e in events[1:]] == [0] * (len(events) - 1)
        assert [p for e in events[1:] for p in e["filePaths"]] == paths
        assert all("fileCount" not in e for e in events[1:])
        assert len({e["eventId"] for e in events}) == len(events)

    @pytest.mark.parametrize("text", ["\u6f22" * 100, "\U0001F600" * 100, "a\"b\\c" * 40])
    def test_every_message_stays_under_the_queue_limit_for_any_characters(self, sqs, text):
        # 700 paths of 100 CJK characters serialize to 3 bytes a character; before D3 the first
        # message was 389,357 bytes (limit 262,144) and the whole action was lost.
        paths = [f"/{text}{i:04d}" for i in range(700)]
        assert usageMetrics.record_event("dl", "db1", "ast1", "u1", file_paths=paths) is True
        bodies = [c.kwargs["MessageBody"] for c in sqs.send_message.call_args_list]
        assert len(bodies) > 1
        assert max(len(b.encode("utf-8")) for b in bodies) < 262144
        events = [json.loads(b)["events"][0] for b in bodies]
        assert (events[0]["delta"], events[0]["fileCount"]) == (1, 700)
        assert [p for e in events for p in e.get("filePaths", [])] == paths
        for body in bodies:
            UsageMetricMessage.parse_obj(json.loads(body))

    def test_a_list_that_fits_stays_one_message_with_the_counts(self, sqs):
        usageMetrics.record_event("dl", "db1", "ast1", "u1", file_paths=["/\u6f22.bin"] * 5)
        assert sqs.send_message.call_count == 1
        event = json.loads(sqs.send_message.call_args.kwargs["MessageBody"])["events"][0]
        assert (event["delta"], event["fileCount"], len(event["filePaths"])) == (1, 5, 5)

    def test_a_queue_that_cannot_be_reached_ends_the_sending_after_one_try(self, sqs, monkeypatch):
        from botocore.exceptions import ConnectTimeoutError
        monkeypatch.setattr(usageMetrics, "MAX_MESSAGE_BYTES", 100)
        sqs.send_message.side_effect = ConnectTimeoutError(endpoint_url="https://sqs.example")
        paths = [f"/dir/file-{i:03d}.bin" for i in range(20)]
        assert usageMetrics.record_event("dl", "db1", "ast1", "u1", file_paths=paths) is False
        # Not one attempt per message: a dead endpoint costs one timeout, not one per chunk (D4).
        assert sqs.send_message.call_count == 1

    def test_no_message_is_started_past_the_send_budget(self, sqs, monkeypatch):
        monkeypatch.setattr(usageMetrics, "MAX_MESSAGE_BYTES", 100)
        clock = iter([0.0, 0.1, 99.0, 99.1, 99.2, 99.3, 99.4, 99.5, 99.6, 99.7, 99.8, 99.9] + [100.0] * 50)
        monkeypatch.setattr(usageMetrics, "time", SimpleNamespace(monotonic=lambda: next(clock)))
        paths = [f"/dir/file-{i:03d}.bin" for i in range(20)]
        assert usageMetrics.record_event("dl", "db1", "ast1", "u1", file_paths=paths) is False
        assert sqs.send_message.call_count == 1

    def test_a_refused_message_does_not_stop_the_others(self, sqs, monkeypatch):
        monkeypatch.setattr(usageMetrics, "MAX_MESSAGE_BYTES", 100)
        sqs.send_message.side_effect = [RuntimeError("refused")] + [{}] * 50
        paths = [f"/dir/file-{i:03d}.bin" for i in range(20)]
        assert usageMetrics.record_event("dl", "db1", "ast1", "u1", file_paths=paths) is False
        assert sqs.send_message.call_count > 2

    def test_an_action_without_files_carries_no_file_fields(self, sqs):
        usageMetrics.record_event("wf", "db1", "ast1", "u1", event_time=datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc))
        event = json.loads(sqs.send_message.call_args.kwargs["MessageBody"])["events"][0]
        assert "filePaths" not in event and "fileCount" not in event
        assert event["time"] == "2026-01-02T03:04:05.000Z"

    def test_the_user_id_label_is_bounded(self, sqs):
        usageMetrics.record_event("dl", "db1", "ast1", "u" * 1000)
        event = json.loads(sqs.send_message.call_args.kwargs["MessageBody"])["events"][0]
        assert len(event["userId"]) == 256


@pytest.mark.unit
class TestWorkflowRunRecording:
    """`record_workflow_run`: one run is one event per distinct live asset, sent together."""

    def _events(self, sqs):
        events = []
        for call in sqs.send_message.call_args_list:
            events.extend(json.loads(call.kwargs["MessageBody"])["events"])
        return events

    def test_every_asset_gets_one_event_in_one_message(self, sqs):
        assert usageMetrics.record_workflow_run([("db1", "a1"), ("db1", "a2"), ("db2", "a1")], "alice") is True
        assert sqs.send_message.call_count == 1
        events = self._events(sqs)
        assert [(e["databaseId"], e["assetId"]) for e in events] == [("db1", "a1"), ("db1", "a2"), ("db2", "a1")]
        assert {e["metricId"] for e in events} == {"wf"}
        assert {e["delta"] for e in events} == {1}

    def test_a_repeated_asset_counts_once(self, sqs):
        usageMetrics.record_workflow_run([("db1", "a1"), ("db1", "a1")], "alice")
        assert len(self._events(sqs)) == 1

    def test_the_archived_partition_and_empty_ids_are_skipped(self, sqs):
        assert usageMetrics.record_workflow_run([("db1#deleted", "a1"), ("db1", ""), ("", "a1")], "alice") is False
        sqs.send_message.assert_not_called()

    def test_many_assets_split_at_the_message_event_limit(self, sqs):
        limit = _models.MAX_EVENTS_PER_MESSAGE
        usageMetrics.record_workflow_run([("db1", f"asset-{i}") for i in range(limit + 1)], "alice")
        assert sqs.send_message.call_count == 2
        for call in sqs.send_message.call_args_list:
            UsageMetricMessage.parse_raw(call.kwargs["MessageBody"])

    def test_a_trigger_launch_keeps_its_system_actor_label(self, sqs):
        usageMetrics.record_workflow_run([("db1", "a1")], "SYSTEM_USER")
        assert self._events(sqs)[0]["userId"] == "SYSTEM_USER"

    def test_the_switch_off_sends_nothing(self, sqs, monkeypatch):
        monkeypatch.setenv("USAGE_METRICS_ENABLED", "false")
        assert usageMetrics.record_workflow_run([("db1", "a1")], "alice") is False
        sqs.send_message.assert_not_called()

    def test_an_unreachable_queue_never_raises_and_is_one_attempt(self, sqs):
        sqs.send_message.side_effect = usageMetrics.ConnectTimeoutError(endpoint_url="x")
        assert usageMetrics.record_workflow_run([("db1", "a1"), ("db1", "a2")], "alice") is False
        assert sqs.send_message.call_count == 1


@pytest.mark.unit
class TestUploadRecording:
    def test_a_user_upload_is_one_ul_event(self, sqs):
        assert usageMetrics.record_upload("db1", "a1", "alice") is True
        body = json.loads(sqs.send_message.call_args.kwargs["MessageBody"])
        assert [(e["metricId"], e["delta"], e["userId"]) for e in body["events"]] == [("ul", 1, "alice")]
        assert "filePaths" not in body["events"][0]

    def test_a_workflow_output_a_system_write_and_a_preview_send_nothing(self, sqs):
        assert usageMetrics.record_upload("db1", "a1", "alice", workflow_execution_id="e1") is False
        assert usageMetrics.record_upload("db1", "a1", "SYSTEM_USER") is False
        assert usageMetrics.record_upload("db1", "a1", "alice", upload_type="assetPreview") is False
        sqs.send_message.assert_not_called()

    def test_the_external_write_label_is_not_a_system_user(self):
        assert usageMetrics.EXTERNAL_WRITE_ACTOR != "SYSTEM_USER"


@pytest.mark.unit
class TestFavoriteRollupEvent:
    """The favorites API's database roll-up: the one event that may count down."""

    def _body(self, **event):
        base = {"eventId": "e1", "metricId": "fav", "time": format_event_time(datetime(2026, 12, 25, 9, 30)),
                "userId": "u1", "databaseId": "db1", "assetId": "ast1", "variant": "databaseRollup", "delta": -1}
        base.update(event)
        return {"version": 1, "events": [base]}

    def test_the_favorite_rollup_may_be_negative(self):
        assert UsageMetricMessage.parse_obj(self._body()).events[0].delta == -1

    @pytest.mark.parametrize("change", [{"metricId": "dl"}, {"variant": None}, {"variant": "other"}, {"metricId": "ul"}])
    def test_no_other_event_may_count_down(self, change):
        with pytest.raises(ValidationError):
            UsageMetricMessage.parse_obj(self._body(**change))

    def test_the_sender_sends_a_signed_event_and_never_raises(self, sqs):
        assert usageMetrics.record_favorite_rollup("db1", "ast1", "alice", -3) is True
        sent = json.loads(sqs.send_message.call_args.kwargs["MessageBody"])["events"][0]
        assert (sent["metricId"], sent["variant"], sent["delta"], sent["databaseId"]) == ("fav", "databaseRollup", -3, "db1")
        sqs.send_message.side_effect = RuntimeError("down")
        assert usageMetrics.record_favorite_rollup("db1", "ast1", "alice", 1) is False

    def test_a_decrement_is_delayed_so_it_cannot_overtake_the_increment_it_undoes(self, sqs):
        # L9-D4: a favorite and its removal sent seconds apart reached the aggregator in the other order,
        # which left a database total of 1. Decrements wait; increments go at once.
        usageMetrics.record_favorite_rollup("db1", "ast1", "alice", -1)
        assert sqs.send_message.call_args.kwargs["DelaySeconds"] == usageMetrics.ROLLUP_DECREMENT_DELAY_SECONDS
        assert usageMetrics.ROLLUP_DECREMENT_DELAY_SECONDS >= 30
        usageMetrics.record_favorite_rollup("db1", "ast1", "alice", 1)
        assert "DelaySeconds" not in sqs.send_message.call_args.kwargs

    def test_nothing_is_sent_with_the_switch_off_or_a_zero_delta(self, sqs, monkeypatch):
        assert usageMetrics.record_favorite_rollup("db1", "ast1", "alice", 0) is False
        monkeypatch.setenv("USAGE_METRICS_ENABLED", "false")
        assert usageMetrics.record_favorite_rollup("db1", "ast1", "alice", 1) is False
        sqs.send_message.assert_not_called()
