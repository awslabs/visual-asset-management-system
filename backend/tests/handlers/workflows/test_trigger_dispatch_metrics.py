# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Dispatch metrics: the fileUpload dispatcher counts its decisions and writes one embedded-metric line
per invocation (common/workflows/dispatchMetrics.py)."""

import json
from unittest.mock import MagicMock, patch

import pytest

from backend.backend.common.workflows import dispatchMetrics as dm
from backend.tests.handlers.workflows import test_trigger_dispatch_golden_launches as golden
from backend.backend.handlers.workflows.sfn import workflowTriggerDispatch as wd


def _emf_lines(capsys):
    lines = []
    for line in capsys.readouterr().out.splitlines():
        if line.startswith("{") and '"_aws"' in line:
            lines.append(json.loads(line))
    return lines


@pytest.mark.unit
class TestCounters:
    def test_every_counter_starts_at_zero(self):
        assert set(dm.DispatchCounters().snapshot().values()) == {0}
        assert tuple(dm.DispatchCounters().snapshot()) == dm.METRIC_NAMES

    def test_add_and_reset(self):
        counters = dm.DispatchCounters()
        counters.add(dm.LAUNCHES_STARTED)
        counters.add(dm.LAUNCHES_STARTED, 2)
        assert counters.snapshot()[dm.LAUNCHES_STARTED] == 3
        counters.reset()
        assert counters.snapshot()[dm.LAUNCHES_STARTED] == 0

    def test_an_unknown_counter_is_refused(self):
        with pytest.raises(KeyError):
            dm.DispatchCounters().add("Nope")

    def test_summary_lists_only_non_zero_counts(self):
        counters = dm.DispatchCounters()
        assert counters.summary() == "no decisions"
        counters.add(dm.LAUNCHES_FAILED)
        assert counters.summary() == "LaunchesFailed=1"


@pytest.mark.unit
class TestEmission:
    def test_one_embedded_metric_line_with_every_counter(self, capsys):
        counters = dm.DispatchCounters()
        counters.add(dm.FILES_SEEN, 4)
        dm.emit_dispatch_metrics(counters, deployment="dep-1")
        (line,) = _emf_lines(capsys)
        directive = line["_aws"]["CloudWatchMetrics"][0]
        assert directive["Namespace"] == "VAMS/WorkflowTriggerDispatch"
        assert directive["Dimensions"] == [["Deployment"]]
        assert [m["Name"] for m in directive["Metrics"]] == list(dm.METRIC_NAMES)
        assert {m["Unit"] for m in directive["Metrics"]} == {"Count"}
        assert line["Deployment"] == "dep-1"
        assert line[dm.FILES_SEEN] == 4 and line[dm.LAUNCHES_STARTED] == 0

    def test_a_failing_write_never_raises(self):
        with patch("sys.stdout.write", side_effect=OSError("closed")):
            dm.emit_dispatch_metrics(dm.DispatchCounters(), deployment="d")


@pytest.mark.unit
class TestDispatcherCounts:
    def test_the_mixed_batch_is_counted_by_decision(self, capsys):
        golden._run()
        (line,) = _emf_lines(capsys)
        assert {name: line[name] for name in dm.METRIC_NAMES} == {
            "FilesSeen": 5,
            "FilesResolved": 3,
            "LaunchesStarted": 4,
            "LaunchesLockRefused": 1,
            "LaunchesNotDispatchable": 2,
            "LaunchesExcludedByCapability": 0,
            "LaunchesFailed": 1,
            "FilesDispatchFailed": 0,
            "MessagesRetried": 0,
            "LaunchesRateDeferred": 0,
            "LaunchesRateDeadLettered": 0,
            "LaunchesQueueFullDeferred": 0,
            "UploadSessionsSeen": 0,
            "UploadSessionLaunchesDuplicate": 0,
            "LaunchesLockDeferred": 0,
            "UploadSessionFilesNotLaunched": 0,
            "LaunchesRefusedDeadLettered": 0,
            "UploadSessionLaunchesUnknown": 0,
        }

    def test_the_counts_restart_for_each_invocation(self, capsys):
        golden._run()
        golden._run()
        first, second = _emf_lines(capsys)
        assert first[dm.FILES_SEEN] == second[dm.FILES_SEEN] == 5
        assert second[dm.LAUNCHES_STARTED] == 4

    def test_a_batch_that_raises_still_reports_what_it_decided(self, capsys):
        with patch.object(wd, "_event_source_prefix", ""), \
             patch.object(wd, "_list_fileupload_triggers", return_value=golden.TRIGGERS), \
             patch.object(wd, "_iter_stamped_uploaded_objects", side_effect=AttributeError("bad")):
            with pytest.raises(AttributeError):
                wd.lambda_handler({"Records": [{}]}, MagicMock())
        (line,) = _emf_lines(capsys)
        assert line[dm.FILES_SEEN] == 0

    def test_an_unexpected_dispatch_error_counts_per_file_not_as_failed_launches(self, capsys):
        event = golden._event()
        wd._workflow_row_cache.clear()
        with patch.object(wd, "_event_source_prefix", ""), \
             patch.object(wd, "_list_fileupload_triggers", return_value=golden.TRIGGERS), \
             patch.object(wd, "_resolve_asset_relative_key", side_effect=golden._resolve), \
             patch.object(wd, "_launch_matching_triggers", side_effect=RuntimeError("boom")):
            wd.lambda_handler(event, MagicMock())
        (line,) = _emf_lines(capsys)
        assert line[dm.FILES_DISPATCH_FAILED] == 3 and line[dm.FILES_RESOLVED] == 3
        assert line[dm.LAUNCHES_FAILED] == 0

    def test_a_message_returned_for_retry_is_counted_and_its_file_counted_again_on_the_next_receive(self, capsys):
        event = {"Records": golden._event()["Records"][:1]}
        for _ in range(2):  # SQS redelivers the message: the same file is seen twice
            wd._workflow_row_cache.clear()
            with patch.object(wd, "_event_source_prefix", ""), \
                 patch.object(wd, "_list_fileupload_triggers", return_value=golden.TRIGGERS), \
                 patch.object(wd, "_resolve_asset_relative_key",
                              side_effect=wd.RegistrationUnavailableError("throttled")):
                response = wd.lambda_handler(event, MagicMock())
            assert response["batchItemFailures"] == [{"itemIdentifier": "m0"}]
        first, second = _emf_lines(capsys)
        for line in (first, second):
            assert line[dm.MESSAGES_RETRIED] == 1 and line[dm.FILES_SEEN] == 1
            assert line[dm.FILES_RESOLVED] == 0

    def test_no_triggers_means_no_metric_line(self, capsys):
        with patch.object(wd, "_list_fileupload_triggers", return_value=[]):
            wd.lambda_handler({"Records": []}, MagicMock())
        assert _emf_lines(capsys) == []
