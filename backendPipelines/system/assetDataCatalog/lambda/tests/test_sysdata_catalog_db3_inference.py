#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Schema inference for ROS 2 ``.db3`` bags: definition sources, variants, skips and what is read."""

import struct

import pytest

from sysdata_catalog_db3_fixtures import (custom_cdr, db3_bytes, definition_text, imu_cdr, rosbags_db3_bytes,
                                          standard_recording, string_cdr)
from sysdata_catalog_fixtures import FakeAsset
from sysdata_catalog_harness import load_local

pytestmark = pytest.mark.unit


def infer(files):
    asset = FakeAsset()
    for key, data in files.items():
        asset.put(key, data)
    return asset, asset.infer()


def tables_of(result):
    return {table["topics"][0]: table for table in result.document["tables"]}


def column_names(table):
    return [column["name"] for column in table["columns"]]


def test_a_schema_4_bag_gives_one_table_per_topic_with_decoded_columns():
    _, result = infer({"/bag/run_0.db3": db3_bytes()})
    tables = tables_of(result)
    assert sorted(tables) == ["/camera/image_raw", "/chatter", "/imu"]
    imu = tables["/imu"]
    assert imu["format"] == "db3" and imu["source"] == "extract" and imu["location"] == "bag/"
    assert imu["match"] == ["bag/*.db3"] and imu["timeColumn"] == "log_time_ns" and imu["timeUnit"] == "ns"
    names = column_names(imu)
    assert names[:3] == ["header", "orientation", "orientation_covariance"] and names[-1] == "payload_bytes"
    assert column_names(tables["/chatter"]) == ["data", "payload_bytes"]
    assert result.skipped == [] and result.unmatched_files == []


def test_a_humble_bag_without_definitions_resolves_standard_types_from_the_shipped_set():
    recording = standard_recording()
    _, result = infer({"/bag/run_0.db3": db3_bytes(recording, schema_version=3, distro="humble")})
    tables = tables_of(result)
    assert column_names(tables["/chatter"]) == ["data", "payload_bytes"]
    assert "angular_velocity" in column_names(tables["/imu"])


@pytest.mark.parametrize("version", [1, 2])
def test_a_bag_before_schema_3_has_no_distro_and_resolves_types_every_distro_agrees_on(version):
    _, result = infer({"/bag/run_0.db3": db3_bytes(schema_version=version)})
    tables = tables_of(result)
    # std_msgs/String is identical in every shipped distro: it resolves without a hint.
    assert column_names(tables["/chatter"]) == ["data", "payload_bytes"]


def test_a_type_without_a_definition_gets_an_envelope_only_table():
    recording = standard_recording() + [("/custom", "vams_test_msgs/msg/Custom", [(5, custom_cdr(3))])]
    _, result = infer({"/bag/a.db3": db3_bytes(recording)})
    tables = tables_of(result)
    assert column_names(tables["/custom"]) == ["payload_bytes"]
    assert result.skipped == []


def test_the_in_file_definition_wins_over_the_shipped_one():
    text = "string label\nint32 count\n"
    recording = [("/chatter", "std_msgs/msg/String", [(1, string_cdr("x"))])]
    _, result = infer({"/b/a.db3": db3_bytes(recording, definitions={"std_msgs/msg/String": ("ros2msg", text)})})
    assert column_names(tables_of(result)["/chatter"]) == ["label", "count", "payload_bytes"]


def test_an_in_file_ros2idl_definition_is_envelope_only():
    recording = [("/chatter", "std_msgs/msg/String", [(1, string_cdr("x"))])]
    _, result = infer({"/b/a.db3": db3_bytes(recording, definitions={"std_msgs/msg/String": ("ros2idl", "module")})})
    assert column_names(tables_of(result)["/chatter"]) == ["payload_bytes"]


def test_a_topic_that_is_not_cdr_is_envelope_only():
    _, result = infer({"/b/a.db3": db3_bytes(serialization={"/chatter": "json"})})
    assert column_names(tables_of(result)["/chatter"]) == ["payload_bytes"]


def test_an_unknown_distro_resolves_only_the_types_every_shipped_distro_agrees_on():
    recording = standard_recording()
    _, result = infer({"/b/a.db3": db3_bytes(recording, schema_version=3, distro="rosbags")})
    tables = tables_of(result)
    assert column_names(tables["/chatter"]) == ["data", "payload_bytes"]
    module = load_local("catalogRosDb3")
    for name in module.SHIPPED_DISTROS:
        types = module.shipped_types(name)
        assert "sensor_msgs/msg/Imu" in types
    differing = [name for name in module.shipped_types("humble")
                 if module.shipped_definition(name, None) is None and name in module.shipped_types("jazzy")]
    assert differing, "the shipped distros differ for some types, so the no-hint rule must leave them out"


def test_a_message_compressed_bag_reads_like_a_plain_one():
    _, plain = infer({"/b/a.db3": db3_bytes()})
    _, compressed = infer({"/b/a.db3": db3_bytes(compress=True)})
    assert plain.document == compressed.document


def test_the_bag_a_second_producer_wrote_is_read():
    _, result = infer({"/bag/bag.db3": rosbags_db3_bytes()})
    assert sorted(tables_of(result)) == ["/camera/image_raw", "/chatter", "/imu"]
    assert "angular_velocity" in column_names(tables_of(result)["/imu"])


def test_a_split_bag_is_one_table_per_topic_over_all_its_files():
    files = {"/bag/run_%d.db3" % number: db3_bytes() for number in range(3)}
    _, result = infer(files)
    assert len(result.document["tables"]) == 3 and result.unmatched_files == []
    assert all(table["match"] == ["bag/*.db3"] for table in result.document["tables"])


def test_two_bags_in_one_folder_merge_by_topic_name():
    first = db3_bytes([("/imu", "sensor_msgs/msg/Imu", [(1, imu_cdr(1))])])
    second = db3_bytes([("/imu", "sensor_msgs/msg/Imu", [(2, imu_cdr(2))]),
                        ("/chatter", "std_msgs/msg/String", [(3, string_cdr("a"))])])
    _, result = infer({"/bag/a_0.db3": first, "/bag/b_0.db3": second})
    assert sorted(tables_of(result)) == ["/chatter", "/imu"]


def test_topic_names_with_slashes_unicode_and_collisions_get_distinct_table_names():
    recording = [("/a/b", "std_msgs/msg/String", [(1, string_cdr("x"))]),
                 ("/a_b", "std_msgs/msg/String", [(1, string_cdr("x"))]),
                 ("/ünï/ça", "std_msgs/msg/String", [(1, string_cdr("x"))])]
    _, result = infer({"/b/a.db3": db3_bytes(recording)})
    names = [table["name"] for table in result.document["tables"]]
    assert len(set(names)) == 3 and all(name == name.lower() for name in names)
    assert sorted(table["topics"][0] for table in result.document["tables"]) == ["/a/b", "/a_b", "/ünï/ça"]


@pytest.mark.parametrize("data,reason", [
    (b"", "emptyFile"),
    (b"SQLite format 3\x00" + b"\x10\x00" * 10, "truncatedContainer"),
    (b"definitely not a database" * 10, "unreadableFile"),
])
def test_empty_truncated_and_foreign_files_are_skipped_with_a_reason(data, reason):
    asset, result = infer({"/b/a.db3": data, "/b/ok_0.db3": db3_bytes()})
    assert result.skipped == [{"relativeFileKey": "/b/a.db3", "reason": reason}]
    assert len(result.document["tables"]) == 3


def test_a_file_cut_in_the_middle_is_truncated():
    data = db3_bytes()
    _, result = infer({"/b/a.db3": data[:len(data) // 2]})
    assert result.skipped == [{"relativeFileKey": "/b/a.db3", "reason": "truncatedContainer"}]


def test_a_utf16_database_is_an_unsupported_variant():
    data = bytearray(db3_bytes())
    struct.pack_into(">I", data, 56, 2)
    _, result = infer({"/b/a.db3": bytes(data)})
    assert result.skipped == [{"relativeFileKey": "/b/a.db3", "reason": "unsupportedVariant"}]
    assert result.document["tables"] == []


def test_a_sqlite_file_that_is_not_a_bag_is_an_unsupported_variant():
    other = db3_bytes(extra_sql=())
    import sqlite3
    import tempfile
    import os
    handle, path = tempfile.mkstemp(suffix=".db3")
    os.close(handle)
    os.unlink(path)
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE notes(id INTEGER PRIMARY KEY, body TEXT)")
    connection.commit()
    connection.close()
    foreign = open(path, "rb").read()
    os.unlink(path)
    assert other
    _, result = infer({"/b/a.db3": foreign})
    assert result.skipped == [{"relativeFileKey": "/b/a.db3", "reason": "unsupportedVariant"}]


def test_a_bag_table_with_an_unexpected_shape_is_an_unsupported_variant():
    recording = standard_recording()
    data = db3_bytes(recording, extra_sql=())
    # topics without its serialization_format column
    import sqlite3
    import tempfile
    import os
    handle, path = tempfile.mkstemp(suffix=".db3")
    os.close(handle)
    os.unlink(path)
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE topics(id INTEGER PRIMARY KEY, name TEXT, type TEXT)")
    connection.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY, topic_id INTEGER, timestamp INTEGER, data BLOB)")
    connection.commit()
    connection.close()
    shaped = open(path, "rb").read()
    os.unlink(path)
    assert data
    _, result = infer({"/b/a.db3": shaped})
    assert result.skipped == [{"relativeFileKey": "/b/a.db3", "reason": "unsupportedVariant"}]


def test_a_stray_wal_file_beside_the_bag_does_not_change_the_result():
    asset = FakeAsset()
    asset.put("/b/a.db3", db3_bytes(wal=True)).put("/b/a.db3-wal", b"\x37\x7f\x06\x82" + b"\x00" * 28)
    result = asset.infer()
    assert len(result.document["tables"]) == 3 and result.skipped == []


def test_the_inference_reads_only_ranges_and_a_bounded_number_of_bytes():
    asset, _ = infer({"/b/a.db3": db3_bytes(page_size=4096)})
    assert asset.object_calls == []
    module = load_local("catalogInference")
    assert sum(end - start for _, start, end in asset.range_calls) <= module.DB3_READ_BYTES_LIMIT
    assert all(end - start <= module.DB3_CHUNK_BYTES for _, start, end in asset.range_calls)


def test_a_failed_read_fails_the_run_and_is_not_a_skip():
    module = load_local("catalogInference")
    asset = FakeAsset()
    asset.put("/b/a.db3", db3_bytes())

    def failing(listed, start, end):
        raise ConnectionResetError("reset")
    with pytest.raises(module.InferenceReadError):
        module.infer_schema(asset.files, failing, asset.read_object)


def test_the_new_reason_is_listed():
    module = load_local("catalogInference")
    assert "unsupportedVariant" in module.SKIP_REASONS


def test_the_definition_text_helper_matches_the_shipped_text_for_a_string():
    module = load_local("catalogRosDb3")
    assert "string data" in definition_text("std_msgs/msg/String")
    assert module.shipped_definition("std_msgs/msg/String", None).decode().strip() == "string data"
