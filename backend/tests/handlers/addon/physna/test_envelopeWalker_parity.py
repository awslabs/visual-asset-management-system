# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The shared envelope walker reads the Physna file-sync batches exactly as Physna's own walk does.

Physna's `_walk_records` is the precedent the walker follows; Physna keeps its own walk (unchanged). For each
batch shape, both walks run the same recorders and must record the same units in the same order and report
the same `(successes, failures)`.
"""

import importlib
import json

import pytest

from tests.handlers.addon.physna.test_physnaSyncBatchFailureReporting import (
    _file_event,
    _pfs,
    _s3_record,
    _s3_sqs_record,
    _sqs_record,
    _stream_sqs_record,
)

ew = importlib.import_module("common.indexing.envelopeWalker")

FAILING = {"k2"}


def _nested_bucket_sync_record(message_id, *s3_records):
    inner = {"eventSource": "aws:sqs",
             "body": json.dumps({"Type": "Notification", "Message": json.dumps({"Records": list(s3_records)})})}
    return _sqs_record(message_id, {"Records": [inner], "ASSET_BUCKET_NAME": "vams-bucket"})


def _malformed_body_record(message_id):
    return {"messageId": message_id, "eventSource": "aws:sqs", "body": "{not json"}


FIXTURES = {
    "one-s3": _file_event(_s3_sqs_record("m1", _s3_record("k1"))),
    "two-s3-one-message": _file_event(_s3_sqs_record("m1", _s3_record("k1"), _s3_record("k2"))),
    "stream": _file_event(_stream_sqs_record("m1", "db1:a1:/f.glb")),
    "non-notification": _file_event(_sqs_record("m1", {"Records": [_s3_record("k1")]},
                                                body_type="SubscriptionConfirmation")),
    "bucket-sync-nested": _file_event(_nested_bucket_sync_record("m1", _s3_record("k1"), _s3_record("k2"))),
    "malformed-body": _file_event(_malformed_body_record("m1")),
    "non-sqs": _file_event({"messageId": "m1", "eventSource": "aws:s3", "body": "{}"}),
    "mixed": _file_event(
        _s3_sqs_record("m1", _s3_record("k1"), _s3_record("k2")),
        _stream_sqs_record("m2", "db1:a1:/f.glb"),
        _malformed_body_record("m3"),
        _nested_bucket_sync_record("m4", _s3_record("k3")),
        _s3_sqs_record("m5", _s3_record("k4")),
    ),
}


def _recorders(seen):
    def on_s3(record):
        seen.append(("s3", json.dumps(record, sort_keys=True)))
        return record["s3"]["object"]["key"] not in FAILING

    def on_stream(message):
        seen.append(("dynamodb", json.dumps(message, sort_keys=True)))
        return True

    return on_s3, on_stream


@pytest.mark.unit
@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_the_walker_matches_physnas_walk(name, monkeypatch):
    physna_seen, walker_seen = [], []
    on_s3, on_stream = _recorders(physna_seen)
    monkeypatch.setattr(_pfs, "_safe_handle_s3_record", on_s3)
    monkeypatch.setattr(_pfs, "_safe_handle_file_metadata_stream", on_stream)
    physna = _pfs._walk_records(json.loads(json.dumps(FIXTURES[name])))

    w_s3, w_stream = _recorders(walker_seen)
    walker = ew.walk_with_failures(json.loads(json.dumps(FIXTURES[name])), {"s3": w_s3, "dynamodb": w_stream})

    assert walker_seen == physna_seen
    assert walker == physna


@pytest.mark.unit
def test_the_mixed_batch_exercises_successes_and_failures(monkeypatch):
    seen = []
    on_s3, on_stream = _recorders(seen)
    successes, failures = ew.walk_with_failures(json.loads(json.dumps(FIXTURES["mixed"])),
                                                {"s3": on_s3, "dynamodb": on_stream})
    assert successes == 4
    assert failures == [{"itemIdentifier": "m1"}, {"itemIdentifier": "m3"}]
