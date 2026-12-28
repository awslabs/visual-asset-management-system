#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Per-topic health statistics: the tracker's arithmetic, the stored document, and extraction of db3 and MCAP bags."""

import json

import pytest
from moto import mock_aws

import catalogTopicStats as stats
from itemValidation import ResultInvalid, _index_value
from sysdata_catalog_aws import aws_environment
from sysdata_catalog_db3_fixtures import db3_bytes, mcap_of, string_cdr
from sysdata_catalog_extract_world import ExtractWorld
from sysdata_catalog_fixtures import FakeAsset

pytestmark = pytest.mark.unit

SECOND = 1_000_000_000


def track(times):
    tracker = stats.TopicTracker()
    for time_ns in times:
        tracker.observe(time_ns)
    return tracker.entry("/t")


def test_a_steady_topic_has_its_rate_and_no_defects():
    entry = track([i * SECOND // 10 for i in range(11)])
    assert entry["message_count"] == 11
    assert entry["rate_hz"] == pytest.approx(10.0)
    assert (entry["max_gap_ns"], entry["out_of_order_count"], entry["clock_jump_count"]) == (SECOND // 10, 0, 0)
    assert (entry["first_time_ns"], entry["last_time_ns"]) == (0, SECOND)


def test_a_gap_an_out_of_order_message_and_a_clock_jump_are_counted_apart():
    # steady, a 5 s gap, one message 1 s early, then a reset 2 hours back
    times = [0, SECOND, 2 * SECOND, 7 * SECOND, 6 * SECOND, 8 * SECOND, 8 * SECOND - 7200 * SECOND]
    entry = track(times)
    assert entry["max_gap_ns"] == 5 * SECOND
    assert entry["out_of_order_count"] == 1
    assert entry["clock_jump_count"] == 1
    assert entry["message_count"] == 7
    assert entry["first_time_ns"] == 8 * SECOND - 7200 * SECOND
    assert entry["last_time_ns"] == 8 * SECOND


def test_a_forward_clock_jump_is_a_jump_and_the_largest_gap():
    entry = track([0, SECOND, SECOND + 2 * 3600 * SECOND])
    assert entry["clock_jump_count"] == 1
    assert entry["max_gap_ns"] == 2 * 3600 * SECOND
    assert entry["out_of_order_count"] == 0


def test_one_message_and_equal_times_have_no_rate():
    assert track([5])["rate_hz"] is None
    assert track([5, 5, 5])["rate_hz"] is None
    assert track([5, 5, 5])["max_gap_ns"] == 0


def test_the_document_is_bounded_and_flags_what_it_leaves_out():
    trackers = {}
    for index in range(stats.TOPIC_LIMIT + 5):
        trackers["/t%05d" % index] = stats.TopicTracker()
        trackers["/t%05d" % index].observe(1)
    document = json.loads(stats.document(trackers))
    assert document["truncated"] is True
    assert len(stats.document(trackers)) <= stats.DOCUMENT_BYTES_LIMIT
    assert document["version"] == 1
    long_name = {"/" + "x" * (stats.TOPIC_NAME_LIMIT + 1): stats.TopicTracker()}
    assert json.loads(stats.document(long_name)) == {"version": 1, "truncated": True, "topics": []}
    assert stats.document({}) is None


def test_the_deployment_switch_turns_the_statistics_off(monkeypatch):
    assert stats.enabled()
    monkeypatch.setenv(stats.ENABLED_ENV, "false")
    assert not stats.enabled()
    monkeypatch.setenv(stats.ENABLED_ENV, "true")
    assert stats.enabled()


def test_validation_accepts_a_document_up_to_its_bound_and_refuses_more():
    assert _index_value("topic_stats", "string", "x" * stats.DOCUMENT_BYTES_LIMIT)
    with pytest.raises(ResultInvalid):
        _index_value("topic_stats", "string", "x" * (stats.DOCUMENT_BYTES_LIMIT + 1))
    with pytest.raises(ResultInvalid):
        _index_value("topics_other", "string", "x" * 5000)


@pytest.fixture()
def world(monkeypatch, tmp_path):
    aws_environment(monkeypatch)
    with mock_aws():
        yield ExtractWorld(tmp_path)


def recording():
    """/a: steady, a 5 s gap, one early message, a 2 hour reset; /b: five steady messages."""
    base = 10_000 * SECOND
    times = [base + t * SECOND for t in (10, 11, 16, 15, 17)] + [base + 17 * SECOND - 7200 * SECOND]
    return [("/a", "std_msgs/msg/String", [(t, string_cdr("m")) for t in times]),
            ("/b", "std_msgs/msg/String", [(base + (20 + i) * SECOND, string_cdr("m")) for i in range(5)])]


def extract(world, key, data):
    version = world.put(key, data)
    document = FakeAsset().put(key, data).infer().document
    names = [table["name"] for table in document["tables"]]
    return world.extract_one(world.item(key, version, tables=names), document)


@pytest.mark.parametrize("key,build", [("/bag/a_0.db3", lambda: db3_bytes(recording())),
                                       ("/bag/a.mcap", lambda: mcap_of(recording()))])
def test_extraction_stores_each_topic_s_statistics_in_the_index_row(world, key, build):
    result = extract(world, key, build())
    assert result["status"] == "ok"
    document = json.loads(result["fileIndexRow"]["topic_stats"])
    by_topic = {entry["topic"]: entry for entry in document["topics"]}
    assert sorted(by_topic) == ["/a", "/b"] and document["truncated"] is False
    a = by_topic["/a"]
    assert (a["message_count"], a["max_gap_ns"], a["out_of_order_count"], a["clock_jump_count"]) == (6, 5 * SECOND, 1, 1)
    assert by_topic["/b"]["rate_hz"] == pytest.approx(1.0)
    assert result["fileIndexRow"]["message_count"] == 11


def test_a_deployment_with_the_statistics_off_stores_none(world, monkeypatch):
    monkeypatch.setenv(stats.ENABLED_ENV, "false")
    result = extract(world, "/bag/a_0.db3", db3_bytes(recording()))
    assert result["status"] == "ok"
    assert result["fileIndexRow"]["topic_stats"] is None
    assert result["fileIndexRow"]["topics"] == ["/a", "/b"]


def test_a_tabular_file_has_no_statistics(world):
    result = extract(world, "/data/a.csv", b"a,b\n1,2\n")
    assert result["fileIndexRow"]["topic_stats"] is None
