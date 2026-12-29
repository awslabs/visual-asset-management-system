# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Rebuild requests of the rules reconcile are coalesced (handlers/buckets/runtimeBucketRules.py, #1735).

Every status change of a run-time registration asks for a rebuild (`request_rules_reconcile`, stamped with
`requestedAt` after the change is written). The function keeps the start time of the last rebuild it
completed with every rule written, and skips, with one log line and no table read or EventBridge call, a
request made before that start (less REBUILD_CLOCK_MARGIN_MS). A burst of 250 changes queued while one rebuild
ran therefore costs that rebuild and one more, not 250. The hourly run and a request without a time always
rebuild; a rebuild that left a rule missing or unwritten serves no request."""

import json
from unittest.mock import MagicMock, patch

import pytest

from backend.backend.handlers.buckets import runtimeBucketRules as rules
from common import runtimeBucketEvents as rbe

ENVIRONMENT = {"ruleNameBase": "rt", "pairs": 1, "regions": ["us-east-1"]}
HOURLY = {"source": "aws.events", "detail-type": "Scheduled Event"}
# What each rule write of the test answers (apply_pattern's outcome).
OUTCOME = {"value": "updated"}


class _Clock:
    def __init__(self, ms):
        self.ms = ms

    def time(self):
        return self.ms / 1000.0


@pytest.fixture
def world(monkeypatch):
    """(clock, scans, writes): the function's clock, the table reads and the EventBridge calls it made."""
    monkeypatch.setenv("RUNTIME_BUCKET_RULES", json.dumps(ENVIRONMENT))
    scans, writes = [], []
    clock = _Clock(1_000_000)

    def apply(region, rule_name, pattern):
        writes.append(rule_name)
        return OUTCOME["value"]

    OUTCOME["value"] = "updated"
    with patch.object(rules, "_last_completed_rebuild", {"startedAt": None}), \
            patch.object(rules, "runtime_rows", lambda: scans.append(clock.ms) or []), \
            patch.object(rules, "apply_pattern", apply), \
            patch.object(rules, "buckets_without_events", lambda rows, account: ([], 0)), \
            patch.object(rules, "emit_bucket_sync_count", MagicMock()), \
            patch.object(rules.time, "time", clock.time):
        yield clock, scans, writes


def _request(at_ms):
    return {"reason": "update", "requestedAt": at_ms}


@pytest.mark.unit
class TestABurstOfRequestsCostsAFewRebuilds:
    def test_requests_made_before_a_completed_rebuild_started_are_skipped(self, world):
        clock, scans, writes = world
        # 250 status changes, each requested in the first second; the first request starts a rebuild at 1 s.
        requests = [_request(1_000_000 + index * 4) for index in range(250)]
        clock.ms = 1_001_000
        assert rules.lambda_handler(requests[0], None).get("skipped") is None
        # The rest reach the function after that rebuild, later than the clock margin.
        clock.ms = 1_001_000 + rules.REBUILD_CLOCK_MARGIN_MS + 1_000
        answers = [rules.lambda_handler(request, None) for request in requests[1:]]
        skipped = [answer for answer in answers if answer.get("skipped")]
        # Only the requests made within the margin before the rebuild started rebuild again (one of them
        # serves the rest).
        assert len(scans) <= 3
        assert len(skipped) >= 247
        assert len(writes) == 2 * len(scans)

    def test_a_skipped_request_reads_nothing_and_calls_no_eventbridge(self, world):
        clock, scans, writes = world
        clock.ms = 2_000_000
        rules.lambda_handler(_request(1_999_000), None)
        reads, calls = len(scans), len(writes)
        clock.ms = 2_010_000
        logger = MagicMock()
        with patch.object(rules, "logger", logger):
            assert rules.lambda_handler(_request(1_990_000), None) == {"skipped": True}
        assert (len(scans), len(writes)) == (reads, calls)
        assert "skipped" in logger.info.call_args.args[0]

    def test_a_request_made_after_the_rebuild_started_rebuilds(self, world):
        clock, scans, _writes = world
        clock.ms = 3_000_000
        rules.lambda_handler(_request(2_999_000), None)
        clock.ms = 3_100_000
        rules.lambda_handler(_request(3_050_000), None)
        assert len(scans) == 2

    def test_a_request_within_the_clock_margin_rebuilds(self, world):
        clock, scans, _writes = world
        clock.ms = 4_000_000
        rules.lambda_handler(_request(3_999_000), None)
        rules.lambda_handler(_request(4_000_000 - rules.REBUILD_CLOCK_MARGIN_MS + 1), None)
        assert len(scans) == 2

    def test_the_hourly_run_and_a_request_without_a_time_always_rebuild(self, world):
        clock, scans, _writes = world
        clock.ms = 5_000_000
        rules.lambda_handler(_request(4_999_000), None)
        for event in (HOURLY, {"checkNotifications": True, "requestedAt": 1}, {"reason": "update"},
                      {"requestedAt": "1"}, {"requestedAt": True}, {"requestedAt": -5}, None):
            rules.lambda_handler(event, None)
        assert len(scans) == 8

    @pytest.mark.parametrize("outcome", [rules.REASON_RULE_MISSING, rules.REASON_RULE_FAILED])
    def test_a_rebuild_that_left_a_rule_unwritten_serves_no_request(self, world, outcome):
        clock, scans, _writes = world
        OUTCOME["value"] = outcome
        clock.ms = 6_000_000
        rules.lambda_handler(_request(5_999_000), None)
        clock.ms = 6_100_000
        rules.lambda_handler(_request(5_990_000), None)
        assert len(scans) == 2


@pytest.mark.unit
class TestTheRequestCarriesItsTime:
    def test_the_request_is_stamped_when_it_is_sent(self):
        client = MagicMock()
        with patch.object(rbe.time, "time", lambda: 1_234.5):
            assert rbe.request_rules_reconcile(client, "vams-rules", "register") is True
        payload = json.loads(client.invoke.call_args.kwargs["Payload"])
        assert payload == {"reason": "register", rbe.RULES_REQUESTED_AT_FIELD: 1_234_500}
        assert rules.RULES_REQUESTED_AT_FIELD == rbe.RULES_REQUESTED_AT_FIELD

    def test_the_table_read_is_strongly_consistent(self):
        table = MagicMock()
        table.scan.return_value = {"Items": []}
        with patch.object(rules, "dynamodb", MagicMock(Table=lambda name: table)), \
                patch.object(rules, "get_table_name", lambda key: "t"):
            rules.runtime_rows()
        assert table.scan.call_args.kwargs["ConsistentRead"] is True


class _Events:
    """An EventBridge client whose DescribeRule and PutRule answer as a test says."""

    def __init__(self, describe_error=None, put_error=None):
        self.describe_error, self.put_error, self.puts = describe_error, put_error, []

    def describe_rule(self, Name):
        if self.describe_error:
            raise rules.ClientError({"Error": {"Code": self.describe_error}}, "DescribeRule")
        return {"Name": Name, "EventPattern": json.dumps({"source": ["aws.s3"]}), "State": "ENABLED"}

    def put_rule(self, **kwargs):
        if self.put_error:
            raise rules.ClientError({"Error": {"Code": self.put_error}}, "PutRule")
        self.puts.append(kwargs)


@pytest.mark.unit
class TestTheRuleReadAndWriteFailures:
    PATTERN = {"source": ["aws.s3"], "detail-type": ["Object Created"], "detail": {"bucket": {"name": ["b"]}}}

    @pytest.mark.parametrize("code,outcome", [("ResourceNotFoundException", rules.REASON_RULE_MISSING),
                                              ("AccessDeniedException", rules.REASON_RULE_FAILED),
                                              ("ThrottlingException", rules.REASON_RULE_FAILED)])
    def test_a_rule_that_cannot_be_read_is_not_written(self, code, outcome):
        events = _Events(describe_error=code)
        with patch.object(rules, "_events_client", lambda region: events):
            assert rules.apply_pattern("us-east-1", "rt-rtBucketsCreated-0", self.PATTERN) == outcome
        assert events.puts == []

    def test_a_refused_write_is_counted_as_a_failed_write(self):
        events = _Events(put_error="AccessDeniedException")
        with patch.object(rules, "_events_client", lambda region: events):
            assert rules.apply_pattern("us-east-1", "rt-rtBucketsCreated-0", self.PATTERN) == rules.REASON_RULE_FAILED

    def test_the_run_counts_each_failure_and_names_them_in_its_summary(self, monkeypatch):
        monkeypatch.setenv("RUNTIME_BUCKET_RULES", json.dumps(ENVIRONMENT))
        counted = MagicMock()
        outcomes = iter([rules.REASON_RULE_FAILED, rules.REASON_RULE_MISSING])
        with patch.object(rules, "_last_completed_rebuild", {"startedAt": None}), \
                patch.object(rules, "runtime_rows", lambda: []), \
                patch.object(rules, "apply_pattern", lambda region, name, pattern: next(outcomes)), \
                patch.object(rules, "emit_bucket_sync_count", counted):
            summary = rules.lambda_handler({"reason": "update"}, None)
            served = rules._last_completed_rebuild["startedAt"]
        assert (summary["failed"], summary["missing"]) == (1, 1)
        assert sorted(call.args[1] for call in counted.call_args_list) == [rules.REASON_RULE_MISSING,
                                                                           rules.REASON_RULE_FAILED]
        assert served is None

    def test_a_table_read_that_fails_fails_the_run_before_any_rule_is_touched(self, monkeypatch):
        monkeypatch.setenv("RUNTIME_BUCKET_RULES", json.dumps(ENVIRONMENT))
        applied = []
        table = MagicMock()
        table.scan.side_effect = rules.ClientError({"Error": {"Code": "ProvisionedThroughputExceededException"}},
                                                   "Scan")
        served = {"startedAt": None}
        with patch.object(rules, "_last_completed_rebuild", served), \
                patch.object(rules, "dynamodb", MagicMock(Table=lambda name: table)), \
                patch.object(rules, "get_table_name", lambda key: "t"), \
                patch.object(rules, "apply_pattern", lambda *args: applied.append(args)), \
                pytest.raises(rules.ClientError):
            rules.lambda_handler({"reason": "update", "requestedAt": 1}, None)
        assert applied == [] and served == {"startedAt": None}
