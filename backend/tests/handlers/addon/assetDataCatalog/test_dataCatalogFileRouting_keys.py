# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Keys the file subscriber meets: the exact object name survives the event envelope, the router's skips and the
init marker's core home."""

import urllib.parse

import pytest
from hypothesis import HealthCheck, given, settings, strategies as st

from backend.backend.handlers.addon.assetDataCatalog import dataCatalogFileRouting
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogFileRouting import (
    Ignore, decode_event_key, skip_reason_for_key)
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogKeys import (
    file_record_key, file_record_prefix, single_file_run_id)
from backend.tests.handlers.addon.assetDataCatalog.dataCatalogSubscriberHarness import (
    UPLOAD_STAMP, invoke_file_sync, put_object, route, s3_event, sent_messages)

pytestmark = pytest.mark.unit

def test_key_with_space_plus_percent_hash_and_unicode_is_catalogued_under_its_exact_key(data_catalog_env):
    real = "a1/runs/day 1/a+b 100% é#2.csv"
    v = put_object(real, b"x", UPLOAD_STAMP)
    record = s3_event("ObjectCreated:Put", real, v)
    assert record["s3"]["object"]["key"] == "a1/runs/day+1/a%2Bb+100%25+%C3%A9%232.csv"
    [a] = route(record).actions
    assert a.relative_file_key == "/runs/day 1/a+b 100% é#2.csv"
    invoke_file_sync([record])
    [m] = sent_messages()                                # the upload joins the asset's batched whole-asset run
    assert (m["relativeFileKey"], m["reason"]) == ("/", "coalesced")
    assert single_file_run_id("db1", "a1", a.relative_file_key, v) == single_file_run_id(
        "db1", "a1", "/runs/day 1/a+b 100% é#2.csv", v)

def test_event_key_is_decoded_exactly_once():
    assert decode_event_key("a1/100%2525.csv") == "a1/100%25.csv"
    assert decode_event_key("a1/a%2Bb.csv") == "a1/a+b.csv"
    assert decode_event_key("a1/a+b.csv") == "a1/a b.csv"
    assert decode_event_key("a1/a%20b.csv") == "a1/a b.csv"

def test_file_record_prefix_matches_file_record_key():
    assert file_record_prefix("/runs/day 1/a+b é#2.csv") == "FILE#5e672410fc98e9a974f383312d95c388e1c22acc#"
    assert file_record_key("/a b.csv", "v1").startswith(file_record_prefix("/a b.csv"))
    assert not file_record_key("/a+b.csv", "v1").startswith(file_record_prefix("/a b.csv"))   # control

def test_skip_reason_for_key_order():
    assert skip_reason_for_key("a1/preview/", None) == "folderMarker"        # before reservedSegment
    assert skip_reason_for_key("a1/preview/x.previewFile.png", None) == "reservedSegment"   # before previewFile
    assert skip_reason_for_key("a1/x.previewFile.png", None) == "previewFile"
    assert skip_reason_for_key("a1/run/init/", None) == "folderMarker"
    for key in ("a1/run/init", "a1/data/initial.csv", "a1/data/x.csv", "a1//x.csv"):
        assert skip_reason_for_key(key, None) is None                       # decided after the bind, not by the key

@pytest.mark.parametrize("key,registration", [
    ("temp-uploads/0123456789ab/a1/data/x.csv", {"bucketId": "b1", "baseAssetsPrefix": "/"}),
    ("p/temp-uploads/0123456789ab/p/a1/data/x.csv", {"bucketId": "b6", "baseAssetsPrefix": "p/"}),
    ("p/temp-uploads/0123456789ab/p/a1/data/x.csv", None)])
def test_staged_upload_key_is_a_reserved_segment(key, registration):
    assert skip_reason_for_key(key, registration) == "reservedSegment"       # staged_upload_key, s3PathPatterns.py:119

def test_init_marker_is_the_core_function():                                # P-5
    assert dataCatalogFileRouting.is_init_marker.__module__.split(".")[-2:] == ["common", "s3PathPatterns"]

@pytest.mark.parametrize("key", ["a1/./x.csv", "a1/../a1/x.csv", "a1/a/../x.csv", "a1/x.csv/."])
def test_path_with_a_dot_segment_is_ignored_and_does_not_fail_its_record(data_catalog_env, key):
    # No key function accepts a "." or ".." segment, so launching it would fail the record on every delivery.
    v = put_object(key, b"x", UPLOAD_STAMP)
    record = s3_event("ObjectCreated:Put", key, v)
    assert route(record).actions == [Ignore("nonCanonicalPath")]
    out = invoke_file_sync([record, s3_event("ObjectRemoved:DeleteMarkerCreated", key, "v1")])
    assert out["batchItemFailures"] == [] and sent_messages() == []


@pytest.mark.parametrize("record", [
    {}, {"s3": None}, {"s3": {}}, {"s3": {"bucket": {}, "object": {}}}, {"s3": {"bucket": {"name": "b"}}},
    {"s3": {"bucket": {"name": 7}, "object": {"key": "k"}}}, {"s3": {"bucket": {"name": "b"}, "object": {"key": 5}}},
    {"s3": {"bucket": {"name": ""}, "object": {"key": "k"}}}, {"s3": {"bucket": {"name": "b"}, "object": {"key": ""}}}])
def test_malformed_s3_record_is_ignored_without_a_read(record):
    ctx = dataCatalogFileRouting.RouteContext(None, None, None, None)      # any use of a client raises
    assert dataCatalogFileRouting.route_s3(record, ctx).actions == [Ignore("malformedRecord")]


@settings(max_examples=200, deadline=None)
@given(st.text(alphabet=st.characters(blacklist_categories=("Cs",)), min_size=1))
def test_event_key_round_trips_every_key_s3_can_form_encode(key):
    assert decode_event_key(urllib.parse.quote_plus(key, safe="/")) == key


@settings(max_examples=100, deadline=None)
@given(st.text(max_size=80), st.one_of(st.none(), st.just({"bucketId": "b1", "baseAssetsPrefix": "p/"})))
def test_skip_reason_never_raises_and_is_one_of_the_three(key, registration):
    assert skip_reason_for_key(key, registration) in (None, "folderMarker", "reservedSegment", "previewFile")


_JSON = st.recursive(st.none() | st.booleans() | st.integers(-5, 5) | st.text(max_size=12),
                     lambda children: st.lists(children, max_size=3)
                     | st.dictionaries(st.sampled_from(["Type", "Message", "Records", "eventSource", "s3", "bucket",
                                                        "object", "key", "name", "body", "eventName"]),
                                       children, max_size=4), max_leaves=12)


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(_JSON, _JSON)
def test_hostile_envelopes_never_raise_and_fail_at_most_their_own_record(data_catalog_env, body, message):
    # Any JSON in the SQS body, and in the SNS Message, is either skipped or reported as that record's failure.
    import json as _json
    notification = {"Type": "Notification", "Message": _json.dumps(message)}
    out = invoke_file_sync([], extra_messages=[_json.dumps(body), _json.dumps(notification), "not json"])
    assert {item["itemIdentifier"] for item in out["batchItemFailures"]} <= {"m0", "m1", "m2"}
    assert {"itemIdentifier": "m2"} in out["batchItemFailures"]            # the text that is not JSON
    assert sent_messages() == []
