# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The shared envelope walker over an indexing consumer's SQS batch (common/indexing/envelopeWalker.py)."""

import importlib
import json
from unittest.mock import patch

import pytest

ew = importlib.import_module("common.indexing.envelopeWalker")
ixe = importlib.import_module("common.indexerEvents")
stamped_bucket_id = ixe.stamped_bucket_id


def _s3(key, bucket="asset-bucket", **extra):
    return {"eventSource": "aws:s3", "eventName": "ObjectCreated:Put",
            "s3": {"bucket": {"name": bucket}, "object": {"key": key}}, **extra}


def _sns(message, type_="Notification"):
    return {"Type": type_, "Message": message if isinstance(message, str) else json.dumps(message)}


def _sqs(message_id, body):
    record = {"eventSource": "aws:sqs", "body": body if isinstance(body, str) else json.dumps(body)}
    if message_id is not None:
        record["messageId"] = message_id
    return record


def _inner_sqs(message):
    """The bucket-sync shape: an inner aws:sqs record wrapping an SNS Notification."""
    return {"eventSource": "aws:sqs", "body": json.dumps(_sns(message))}


def _event(*records):
    return {"Records": list(records)}


def _units(event):
    return [(r.get("messageId"), kind, payload) for r, kind, payload in ew.iter_units(event)]


def _keys(event):
    return [(mid, kind, (p or {}).get("s3", {}).get("object", {}).get("key")) for mid, kind, p in _units(event)]


@pytest.mark.unit
class TestIterUnits:
    def test_nested_s3_records(self):
        event = _event(_sqs("m1", _sns({"Records": [_s3("a"), _s3("b")]})))
        assert _keys(event) == [("m1", "s3", "a"), ("m1", "s3", "b")]

    def test_bucket_sync_sqs_sns_s3(self):
        event = _event(_sqs("m1", _sns({"Records": [_inner_sqs({"Records": [_s3("a")]})]})))
        assert _keys(event) == [("m1", "s3", "a")]

    def test_a_dynamodb_stream_record(self):
        message = {"eventSource": "aws:dynamodb", "eventName": "MODIFY", "dynamodb": {}}
        assert _units(_event(_sqs("m1", _sns(message)))) == [("m1", "dynamodb", message)]

    def test_an_event_name_alone_marks_a_stream_record(self):
        assert _units(_event(_sqs("m1", _sns({"eventName": "INSERT"})))) == [
            ("m1", "dynamodb", {"eventName": "INSERT"})]

    def test_a_reconcile_body(self):
        body = {"eventSource": "vams:reconcile", "reconcileType": "asset", "databaseId": "db1", "assetId": "a1"}
        assert _units(_event(_sqs("m1", body))) == [("m1", "reconcile", body)]
        assert ew.RECONCILE_EVENT_SOURCE == "vams:reconcile"

    def test_reconcile_inside_sns_is_not_a_reconcile_unit(self):
        assert _units(_event(_sqs("m1", _sns({"eventSource": "vams:reconcile"})))) == []

    def test_a_malformed_body(self):
        assert _units(_event(_sqs("m1", "{not json"))) == [("m1", "decodeFailure", None)]

    def test_a_non_dict_body_is_a_decode_failure(self):
        assert _units(_event(_sqs("m1", "[1, 2]"))) == [("m1", "decodeFailure", None)]

    def test_a_malformed_message(self):
        assert _units(_event(_sqs("m1", _sns("{not json")))) == [("m1", "decodeFailure", None)]

    def test_a_malformed_nested_body_fails_its_record_but_its_other_units_run(self):
        bad = {"eventSource": "aws:sqs", "body": "{not json"}
        event = _event(_sqs("m1", _sns({"Records": [bad, _s3("a")]})))
        assert _keys(event) == [("m1", "decodeFailure", None), ("m1", "s3", "a")]

    def test_a_non_sqs_record_is_skipped(self):
        assert _units(_event({"eventSource": "aws:s3", "messageId": "m1", "body": "{}"})) == []

    def test_a_non_notification_body_is_skipped(self):
        assert _units(_event(_sqs("m1", _sns({"Records": [_s3("a")]}, type_="SubscriptionConfirmation")))) == []
        assert _units(_event(_sqs("m2", {"Type": "Notification"}))) == []


@pytest.mark.unit
class TestWalkWithFailures:
    def test_a_mixed_batch(self):
        event = _event(
            _sqs("m1", _sns({"Records": [_s3("a"), _s3("bad")]})),
            _sqs("m2", _sns({"Records": [_s3("b")]})),
            _sqs("m3", "{not json"),
            _sqs("m4", {"eventSource": "vams:reconcile", "reconcileType": "asset"}),
        )
        handlers = {"s3": lambda u: u["s3"]["object"]["key"] != "bad", "reconcile": lambda u: True}
        assert ew.walk_with_failures(event, handlers) == (3, [{"itemIdentifier": "m1"}, {"itemIdentifier": "m3"}])

    def test_a_record_is_reported_once(self):
        event = _event(_sqs("m1", _sns({"Records": [_s3("a"), _s3("b"), _s3("c")]})))
        assert ew.walk_with_failures(event, {"s3": lambda u: False}) == (0, [{"itemIdentifier": "m1"}])

    def test_a_duplicate_message_id_is_reported_once(self):
        event = _event(_sqs("m1", _sns({"Records": [_s3("a")]})), _sqs("m1", _sns({"Records": [_s3("b")]})))
        assert ew.walk_with_failures(event, {"s3": lambda u: False}) == (0, [{"itemIdentifier": "m1"}])

    def test_a_raising_handler_is_a_failure_and_the_batch_continues(self):
        event = _event(_sqs("m1", _sns({"Records": [_s3("a")]})), _sqs("m2", _sns({"Records": [_s3("b")]})))

        def handler(unit):
            if unit["s3"]["object"]["key"] == "a":
                raise ValueError("secret-value")
            return True

        with patch.object(ew, "logger") as log:
            assert ew.walk_with_failures(event, {"s3": handler}) == (1, [{"itemIdentifier": "m1"}])
        assert log.error.call_count == 1
        log.exception.assert_not_called()
        assert "secret-value" not in str(log.mock_calls)

    def test_a_kind_without_a_handler_is_skipped_not_failed(self):
        event = _event(_sqs("m1", _sns({"eventSource": "aws:dynamodb", "eventName": "MODIFY"})))
        assert ew.walk_with_failures(event, {"s3": lambda u: False}) == (0, [])

    def test_a_failed_record_without_a_message_id_is_logged_not_reported(self):
        event = _event(_sqs(None, _sns({"Records": [_s3("a")]})))
        with patch.object(ew, "logger") as log:
            assert ew.walk_with_failures(event, {"s3": lambda u: False}) == (0, [])
        assert log.error.call_count == 1

    def test_no_log_call_carries_a_payload(self):
        event = _event(
            _sqs("m1", _sns({"Records": [_s3("distinctive-key-one")]})),
            _sqs("m2", "{distinctive-broken-body"),
            _sqs("m3", {"eventSource": "vams:reconcile", "assetId": "distinctive-asset-id"}),
        )

        def handler(unit):
            raise RuntimeError("distinctive-error-text")

        with patch.object(ew, "logger") as log:
            ew.walk_with_failures(event, {"s3": handler, "reconcile": handler})
        logged = str(log.mock_calls)
        for value in ("distinctive-key-one", "distinctive-broken-body", "distinctive-asset-id",
                      "distinctive-error-text"):
            assert value not in logged


def _stamped(message, bucket_id):
    return {**message, "ASSET_BUCKET_ID": bucket_id, "ASSET_BUCKET_NAME": "asset-bucket"}


def _s3_payloads(event):
    return [p for _mid, kind, p in _units(event) if kind == "s3"]


@pytest.mark.unit
class TestRegistrationStamp:
    def test_an_s3_unit_carries_the_stamp_of_its_message(self):
        [payload] = _s3_payloads(_event(_sqs("m1", _sns(_stamped({"Records": [_s3("a")]}, "b1")))))
        assert payload["ASSET_BUCKET_ID"] == "b1"

    def test_one_bucket_with_two_registrations_keeps_them_apart(self):
        event = _event(_sqs("m1", _sns(_stamped({"Records": [_s3("a")]}, "b1"))),
                       _sqs("m2", _sns(_stamped({"Records": [_s3("b")]}, "b2"))))
        assert [stamped_bucket_id(p) for _mid, _kind, p in _units(event)] == ["b1", "b2"]

    def test_the_bucket_sync_shape_takes_the_outer_message_stamp(self):
        outer = _stamped({"Records": [_inner_sqs({"Records": [_s3("a")]})]}, "b1")
        [payload] = _s3_payloads(_event(_sqs("m1", _sns(outer))))
        assert stamped_bucket_id(payload) == "b1"

    def test_the_innermost_stamp_wins(self):
        outer = _stamped({"Records": [_inner_sqs(_stamped({"Records": [_s3("a")]}, "b2"))]}, "b1")
        [payload] = _s3_payloads(_event(_sqs("m1", _sns(outer))))
        assert stamped_bucket_id(payload) == "b2"

    def test_a_record_that_carries_a_stamp_keeps_it(self):
        message = _stamped({"Records": [_s3("a", ASSET_BUCKET_ID="b9")]}, "b1")
        [payload] = _s3_payloads(_event(_sqs("m1", _sns(message))))
        assert stamped_bucket_id(payload) == "b9"

    def test_an_unstamped_message_adds_no_key(self):
        [payload] = _s3_payloads(_event(_sqs("m1", _sns({"Records": [_s3("a")]}))))
        assert "ASSET_BUCKET_ID" not in payload

    def test_a_stream_or_reconcile_unit_is_not_stamped(self):
        stream = _stamped({"eventSource": "aws:dynamodb", "eventName": "MODIFY"}, "b1")
        reconcile = {"eventSource": "vams:reconcile", "assetId": "a1"}
        assert _units(_event(_sqs("m1", _sns(stream)), _sqs("m2", reconcile))) == [
            ("m1", "dynamodb", stream), ("m2", "reconcile", reconcile)]


@pytest.mark.unit
class TestParityWithTheFileIndexerHelper:
    """The walker and `common.indexerEvents.s3_records_from_indexer_message` read the file-topic shapes alike.

    They differ in four ways, by design: a malformed `Message` is a `decodeFailure` unit for the walker and
    `[]` for the helper; a stream message is a `dynamodb` unit for the walker and `[]` for the helper; an
    SNS-event message (`Records[].Sns.Message`) and a bare `{"s3": ...}` message give the helper its S3
    record and the walker no `s3` unit; and an inner record carrying `s3` whose `eventSource` is not `aws:s3`
    is read by the helper and skipped by the walker.
    """

    @pytest.mark.parametrize("message", [
        {"Records": [_s3("a")]},
        {"Records": [_s3("a"), _s3("b")]},
        {"Records": [_inner_sqs({"Records": [_s3("a"), _s3("b")]})]},
        {"Records": []},
    ], ids=["one", "two", "bucket-sync-nested", "empty"])
    def test_the_file_topic_shapes_give_the_same_s3_records(self, message):
        assert _s3_payloads(_event(_sqs("m1", _sns(message)))) == ixe.s3_records_from_indexer_message(message)

    def test_where_they_differ(self):
        assert _units(_event(_sqs("m1", _sns("{not json")))) == [("m1", "decodeFailure", None)]
        assert ixe.s3_records_from_indexer_message("{not json") == []

        stream = {"eventSource": "aws:dynamodb", "eventName": "MODIFY"}
        assert _units(_event(_sqs("m1", _sns(stream)))) == [("m1", "dynamodb", stream)]
        assert ixe.s3_records_from_indexer_message(stream) == []

        sns_event = {"Records": [{"Sns": {"Message": json.dumps({"Records": [_s3("a")]})}}]}
        assert _s3_payloads(_event(_sqs("m1", _sns(sns_event)))) == []
        assert ixe.s3_records_from_indexer_message(sns_event) == [_s3("a")]

        bare = {"s3": {"bucket": {"name": "asset-bucket"}, "object": {"key": "a"}}}
        assert _s3_payloads(_event(_sqs("m1", _sns(bare)))) == []
        assert ixe.s3_records_from_indexer_message(bare) == [bare]

        odd = {"Records": [{"eventSource": "other", "s3": {"object": {"key": "a"}}}]}
        assert _s3_payloads(_event(_sqs("m1", _sns(odd)))) == []
        assert ixe.s3_records_from_indexer_message(odd) == odd["Records"]
