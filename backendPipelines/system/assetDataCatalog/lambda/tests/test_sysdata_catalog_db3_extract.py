#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Extraction of ROS 2 ``.db3`` bags: parity with the same recording as MCAP, variants, skips and bounds (moto)."""

import random
import struct

import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_db3_fixtures import (custom_cdr, db3_bytes, imu_cdr, mcap_of, rosbags_db3_bytes,
                                          standard_recording, string_cdr)
from sysdata_catalog_extract_world import ExtractWorld
from sysdata_catalog_fixtures import FakeAsset
from sysdata_catalog_harness import load_local

pytestmark = pytest.mark.unit

DROPPED = ("relative_key", "version_id")


@pytest.fixture()
def world(monkeypatch, tmp_path):
    aws_environment(monkeypatch)
    with mock_aws():
        yield ExtractWorld(tmp_path)


def run(world, key, data):
    """Infer, extract, and return ``(result, {topic: sorted rows})``."""
    version = world.put(key, data)
    document = FakeAsset().put(key, data).infer().document
    names = [table["name"] for table in document["tables"]]
    result = world.extract_one(world.item(key, version, tables=names), document)
    rows = {}
    for table in document["tables"]:
        source = world.keys.source_key(key)
        keys = [part for part in world.part_keys(table["name"]) if "part-%s-" % source in part]
        data_rows = []
        for part in keys:
            data_rows += world.read_part(part).read().to_pylist()
        rows[table["topics"][0]] = sorted(({k: v for k, v in row.items() if k not in DROPPED} for row in data_rows),
                                          key=lambda row: (row["log_time_ns"], row["sequence"]))
    return result, rows


def parity(world, db3, recording=None):
    first, db3_rows = run(world, "/bag/a_0.db3", db3)
    second, mcap_rows = run(world, "/bag/a.mcap", mcap_of(recording))
    assert first["status"] == second["status"] == "ok"
    assert db3_rows == mcap_rows
    return first, db3_rows


def test_the_in_file_definition_bag_equals_the_mcap_of_the_same_recording(world):
    result, rows = parity(world, db3_bytes())
    assert len(rows["/imu"]) == 5 and rows["/imu"][2]["angular_velocity"]["x"] == 3.5
    assert rows["/chatter"][1]["data"] == "hello 1"
    assert rows["/camera/image_raw"][0]["data__bytes"] == 32


def test_the_humble_bag_resolved_from_shipped_definitions_equals_the_mcap(world):
    parity(world, db3_bytes(schema_version=3, distro="humble"))


def test_a_jazzy_distro_bag_resolves_its_own_distros_definitions(world):
    parity(world, db3_bytes(schema_version=3, distro="jazzy"))


def test_a_bag_before_schema_3_resolves_what_every_distro_agrees_on(world):
    recording = [("/chatter", "std_msgs/msg/String", [(5 + i, string_cdr("m%d" % i)) for i in range(4)])]
    parity(world, db3_bytes(recording, schema_version=1), recording)


def test_a_message_compressed_bag_equals_the_mcap(world):
    parity(world, db3_bytes(compress=True))


def test_the_bag_a_second_producer_wrote_equals_the_mcap(world):
    parity(world, rosbags_db3_bytes())


def test_other_page_sizes_do_not_change_the_rows(world):
    parity(world, db3_bytes(page_size=512))
    parity(world, db3_bytes(page_size=65536))


def test_the_file_index_row_names_format_topics_counts_and_times(world):
    first, _ = run(world, "/bag/z_0.db3", db3_bytes())
    row = first["fileIndexRow"]
    assert row["format"] == "db3" and row["extension"] == ".db3"
    assert row["topics"] == ["/camera/image_raw", "/chatter", "/imu"]
    assert row["message_count"] == 9 and row["start_time_ns"] == 1_000_000_000 and row["end_time_ns"] == 3_000_000_000


def test_a_topic_without_a_definition_keeps_its_envelope_columns(world):
    recording = standard_recording() + [("/custom", "vams_test_msgs/msg/Custom",
                                         [(10, custom_cdr(7)), (11, custom_cdr(8))])]
    result, rows = run(world, "/bag/a_0.db3", db3_bytes(recording))
    assert result["status"] == "ok"
    assert [row["payload_bytes"] for row in rows["/custom"]] == [8, 8]
    assert [row["sequence"] for row in rows["/custom"]] == [0, 1]
    assert rows["/custom"][0]["log_time_ns"] == rows["/custom"][0]["publish_time_ns"] == 10


def test_a_message_that_does_not_decode_keeps_its_envelope_and_nulls(world):
    recording = [("/imu", "sensor_msgs/msg/Imu", [(1, imu_cdr(1)), (2, b"\x00\x01\x00\x00\x01"), (3, imu_cdr(3))])]
    result, rows = run(world, "/bag/a_0.db3", db3_bytes(recording))
    assert result["status"] == "ok"
    assert rows["/imu"][1]["header"] is None and rows["/imu"][1]["payload_bytes"] == 5
    assert rows["/imu"][2]["header"]["frame_id"] == "imu_3"


def test_a_stray_wal_file_is_not_read_and_the_main_file_is(world):
    result, rows = run(world, "/bag/a_0.db3", db3_bytes(wal=True))
    assert result["status"] == "ok" and len(rows["/imu"]) == 5


def _skip(world, data, document_data=None):
    key = "/bag/a_0.db3"
    version = world.put(key, data)
    document = FakeAsset().put(key, document_data or db3_bytes()).infer().document
    names = [table["name"] for table in document["tables"]]
    return world.extract_one(world.item(key, version, tables=names), document)


@pytest.mark.parametrize("make,reason", [
    (lambda good: good[:len(good) // 2], "truncatedContainer"),
    (lambda good: b"x" * 5000, "unreadableFile"),
])
def test_truncated_and_foreign_files_are_skipped_and_still_get_a_file_index_row(world, make, reason):
    good = db3_bytes()
    result = _skip(world, make(good), good)
    assert result["status"] == "skipped" and result["reason"] == reason
    assert result["fileIndexRow"]["format"] == "db3" and result["tables"] == []


def test_a_utf16_database_is_an_unsupported_variant(world):
    good = db3_bytes()
    data = bytearray(good)
    struct.pack_into(">I", data, 56, 3)
    result = _skip(world, bytes(data), good)
    assert result["status"] == "skipped" and result["reason"] == "unsupportedVariant"


def test_a_message_for_a_topic_that_is_not_in_the_topics_table_is_unreadable(world):
    import sqlite3
    import tempfile
    import os
    good = db3_bytes()
    handle, path = tempfile.mkstemp(suffix=".db3")
    os.close(handle)
    with open(path, "wb") as stream:
        stream.write(good)
    connection = sqlite3.connect(path)
    connection.execute("INSERT INTO messages(topic_id,timestamp,data) VALUES (999, 1, x'00010000')")
    connection.commit()
    connection.close()
    broken = open(path, "rb").read()
    os.unlink(path)
    result = _skip(world, broken, good)
    assert result["status"] == "skipped" and result["reason"] == "unreadableFile"


def test_random_corruption_never_fails_the_item_with_anything_but_a_skip(world):
    good = db3_bytes(page_size=1024)
    generator = random.Random(5)
    seen = set()
    for number in range(25):
        data = bytearray(good)
        for _ in range(generator.choice([1, 3, 20])):
            data[generator.randrange(len(data))] = generator.randrange(256)
        result = _skip(world, bytes(data), good)
        assert result["status"] in ("ok", "skipped")
        seen.add(result.get("reason"))
    assert seen - {None} <= {"unreadableFile", "truncatedContainer", "unsupportedVariant", "extractLimitExceeded"}


def test_a_compressed_message_that_declares_more_than_the_bound_is_refused(world):
    import zstandard
    module = load_local("catalogRosDb3")
    bomb = zstandard.ZstdCompressor().compress(b"\x00" * (module.MESSAGE_BYTES_LIMIT + 1))
    assert len(bomb) < 4096
    with pytest.raises(load_local("catalogSqlite").SqliteLimit):
        module.decompress_message(bomb)
    assert module.decompress_message(zstandard.ZstdCompressor().compress(b"abc")) == b"abc"
    assert module.decompress_message(b"\x00\x01\x00\x00plain") == b"\x00\x01\x00\x00plain"


def test_a_compressed_message_of_unknown_size_is_cut_at_the_bound():
    import zstandard
    module = load_local("catalogRosDb3")
    sqlite = load_local("catalogSqlite")
    compressor = zstandard.ZstdCompressor(write_content_size=False)
    stream_bytes = compressor.compress(b"\x00" * (1 << 20))
    assert module.decompress_message(stream_bytes, limit=1 << 21) == b"\x00" * (1 << 20)
    with pytest.raises(sqlite.SqliteLimit):
        module.decompress_message(stream_bytes, limit=1 << 19)
    with pytest.raises(sqlite.SqliteUnreadable):
        module.decompress_message(b"\x28\xb5\x2f\xfd" + b"garbage")


def test_a_row_for_a_compressed_message_that_is_not_zstd_stays_plain(world):
    recording = [("/chatter", "std_msgs/msg/String", [(1, string_cdr("x"))])]
    result, rows = run(world, "/bag/a_0.db3", db3_bytes(recording))
    assert rows["/chatter"][0]["data"] == "x"


def test_the_extractor_formats_know_db3():
    extract = load_local("catalogExtract")
    plan = load_local("catalogPlan")
    assert extract.file_format("/a/b_0.db3") == (".db3", "db3")
    assert "db3" in extract.CONTAINER_FORMATS and "db3" in plan.CONTAINER_FORMATS
    assert extract.file_format("/a/b.db3-wal") == (".db3-wal", "other")
