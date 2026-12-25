# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A body a consumer of the indexer messages cannot read is logged once with its shape and counted
(`common/indexerEvents.UnreadableMessages`), and the shared envelope walk reports each part it skips
(#1735).

The shape names the JSON type and the top-level key names, never a value: a body can carry an object key,
a file name or a metadata value, and none of them may reach the log. The count is one embedded-metric line
per invocation (`UnreadableIndexerMessages`, namespace `VAMS/Indexing`, dimensions `Deployment` and
`Consumer`). The module is read through `sys.modules` so the controls below run against any version of it.
"""

import json
import sys
from unittest.mock import MagicMock

import pytest

from common import vamsObjectTags

ixe = sys.modules["common.indexerEvents"]

SECRET = "user-data-7f2a-value"
SECRET_KEY = "secret folder/private-file-7f2a.glb"


def _s3_record(key="a1/model.glb"):
    return {"eventSource": "aws:s3", "eventName": "ObjectCreated:Put",
            "s3": {"bucket": {"name": "b"}, "object": {"key": key}}}


def _notification(message):
    return {"Type": "Notification", "Message": json.dumps(message)}


def _metric_lines(output):
    return [json.loads(line) for line in output.splitlines()
            if line.startswith("{") and '"UnreadableIndexerMessages"' in line]


@pytest.mark.unit
class TestTheShapeNamesNoValue:
    @pytest.mark.parametrize("value, shape", [
        ({"b": SECRET, "a": {"nested": SECRET}}, "object with keys [a, b]"),
        (json.dumps({"Records": SECRET}), "JSON object with keys [Records]"),
        ("not json " + SECRET, "text that is not JSON (29 characters)"),
        (json.dumps([SECRET, SECRET]), "JSON array of 2 item(s)"),
        (json.dumps(SECRET), "JSON text (22 characters)"),
        ([1, 2, 3], "array of 3 item(s)"),
        (None, "null"),
        (True, "boolean"),
        (7, "number"),
        (b"\xff not json", "text that is not JSON (10 characters)"),
    ])
    def test_each_kind_of_body(self, value, shape):
        assert ixe.body_shape(value) == shape
        assert SECRET not in ixe.body_shape(value)

    def test_key_names_are_bounded_and_reduced(self):
        keys = {f"k{i:02d}": 1 for i in range(12)}
        keys["line\nbreak " + "x" * 80] = 1
        shape = ixe.body_shape(keys)
        assert shape.startswith("object with keys [k00, k01,") and shape.endswith(" +3 more")
        assert "\n" not in shape
        assert ixe.body_shape({"x" * 100: 1}) == "object with keys [" + "x" * 64 + "...]"


@pytest.mark.unit
class TestUnreadableMessagesLogsEachOnceAndCounts:
    def test_one_warning_per_body_and_one_metric_line_per_invocation(self, capsys, monkeypatch):
        monkeypatch.setenv("VAMS_RESOURCE_PARAM_PREFIX", "/vams-prod/resourceNames")
        log = MagicMock()
        unreadable = ixe.UnreadableMessages("someIndexer", log)
        unreadable.note("SQS body", {"objectKey": SECRET_KEY})
        unreadable.note("SNS Message", "not json")
        assert log.warning.call_count == 2
        first = log.warning.call_args_list[0].args[0]
        assert "someIndexer" in first and "SQS body" in first and "objectKey" in first
        assert SECRET_KEY not in repr(log.mock_calls)

        assert unreadable.report() == 2
        [line] = _metric_lines(capsys.readouterr().out)
        assert line["UnreadableIndexerMessages"] == 2
        assert (line["Deployment"], line["Consumer"]) == ("vams-prod", "someIndexer")
        [directive] = line["_aws"]["CloudWatchMetrics"]
        assert directive["Namespace"] == "VAMS/Indexing"
        assert directive["Dimensions"] == [["Deployment", "Consumer"]]
        assert directive["Metrics"] == [{"Name": "UnreadableIndexerMessages", "Unit": "Count"}]

        # The count starts again; an invocation with nothing unreadable writes no line.
        assert unreadable.report() == 0
        assert _metric_lines(capsys.readouterr().out) == []

    def test_a_logger_that_raises_does_not_fail_the_consumer(self):
        log = MagicMock()
        log.warning.side_effect = RuntimeError("log sink down")
        unreadable = ixe.UnreadableMessages("someIndexer", log)
        unreadable.note("SQS body", {})
        assert unreadable.count == 1

    @pytest.mark.parametrize("prefix", ["/vams-prod/resourceNames", "vams-a/x/", "", "/"])
    def test_the_deployment_dimension_follows_the_bucket_sync_rule(self, monkeypatch, prefix):
        monkeypatch.setenv("VAMS_RESOURCE_PARAM_PREFIX", prefix)
        assert ixe.metric_deployment() == vamsObjectTags.metric_deployment()


@pytest.mark.unit
class TestTheEnvelopeWalkReportsWhatItSkips:
    @staticmethod
    def _readable_shapes(record):
        return [
            {"Records": [{"eventSource": "aws:sqs", "body": json.dumps(_notification({"Records": [record]}))}]},
            {"Records": [{"eventSource": "aws:sqs", "body": json.dumps({"Records": [record]})}]},
            {"Records": [{"EventSource": "aws:sns", "Sns": {"Message": json.dumps({"Records": [record]})}}]},
            _notification({"Records": [record]}),
            {"Records": [record]},
            record,
        ]

    def test_control_every_readable_shape_yields_its_records(self):
        record = _s3_record()
        for shape in self._readable_shapes(record):
            assert ixe.s3_records_from_indexer_message(shape) == [record]

    def test_a_readable_shape_notes_nothing(self):
        record = _s3_record()
        for shape in self._readable_shapes(record):
            unreadable = ixe.UnreadableMessages("c", MagicMock())
            assert ixe.s3_records_from_indexer_message(shape, unreadable) == [record]
            assert unreadable.count == 0

    def test_each_unreadable_nested_body_is_noted_once_and_the_rest_is_read(self):
        record = _s3_record()
        message = {"Records": [
            {"eventSource": "aws:sqs", "body": json.dumps({"objectKey": SECRET_KEY})},
            {"eventSource": "aws:sqs", "body": "not json"},
            {"eventSource": "aws:sqs", "body": json.dumps(_notification({"Records": [record]}))},
            {"eventSource": "aws:sqs", "body": json.dumps({"Type": "Notification", "Message": "not json"})},
            {"something": "else"},
            "not a record",
        ]}
        log = MagicMock()
        unreadable = ixe.UnreadableMessages("c", log)
        assert ixe.s3_records_from_indexer_message(message, unreadable) == [record]
        assert unreadable.count == 5 and log.warning.call_count == 5
        assert SECRET_KEY not in repr(log.mock_calls)

    @pytest.mark.parametrize("message", ["not json", {"unexpected": SECRET}, json.dumps([1]), None])
    def test_a_message_that_yields_nothing_is_noted_once(self, message):
        unreadable = ixe.UnreadableMessages("c", MagicMock())
        assert ixe.s3_records_from_indexer_message(message, unreadable) == []
        assert unreadable.count == 1

    def test_without_a_collector_the_walk_is_as_before(self):
        assert ixe.s3_records_from_indexer_message({"unexpected": SECRET}) == []
        assert ixe.s3_records_from_indexer_message("not json") == []
