#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""ROS 2 bags, slice 2: the producer's sidecar definitions file and file-compressed bags (``.db3.zstd``)."""

import io
import os
import tempfile

import pytest
import zstandard
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_db3_fixtures import custom_cdr, db3_bytes, mcap_of, standard_recording, string_cdr
from sysdata_catalog_extract_world import ExtractWorld
from sysdata_catalog_fixtures import FakeAsset
from sysdata_catalog_harness import load_local

pytestmark = pytest.mark.unit

SIDECAR = ("MSG: vams_test_msgs/Custom\nint32 value\nvams_test_msgs/Inner inner\n" + "=" * 80 +
           "\nMSG: vams_test_msgs/Inner\nstring label\n").encode()
CUSTOM = [("/custom", "vams_test_msgs/msg/Custom", [(10, custom_cdr(7) + b"\x02\x00\x00\x00z\x00"),
                                                    (11, custom_cdr(8) + b"\x02\x00\x00\x00y\x00")])]
SIDECAR_NAME = "ros2-message-definitions.txt"


def compress(data, **options):
    return zstandard.ZstdCompressor(**options).compress(data)


def columns(table):
    return [column["name"] for column in table["columns"]]


def by_topic(result):
    return {table["topics"][0]: table for table in result.document["tables"]}


# -- the sidecar parser --------------------------------------------------------------------------------------------

def test_the_sidecar_gives_each_type_its_section_and_the_sections_it_needs():
    module = load_local("catalogRosDb3")
    sidecar = module.parse_sidecar(SIDECAR)
    assert len(sidecar) == 2 and "vams_test_msgs/msg/Custom" in sidecar and "vams_test_msgs/Custom" in sidecar
    text = sidecar["vams_test_msgs/msg/Custom"].decode()
    assert text.startswith("int32 value") and "MSG: vams_test_msgs/Inner" in text and "string label" in text
    assert sidecar["vams_test_msgs/Inner"].decode().strip() == "string label"
    assert sidecar.get("other/Type") is None and "other/msg/Type" not in sidecar


def test_nested_types_resolve_in_their_package_and_in_std_msgs():
    module = load_local("catalogRosDb3")
    data = ("MSG: pkg/Outer\nstd_msgs/Header header\nInner inner\nHeader h2\n" + "=" * 80 + "\nMSG: pkg/Inner\nint8 a\n"
            + "=" * 80 + "\nMSG: std_msgs/Header\nint32 seq\n").encode()
    text = module.parse_sidecar(data)["pkg/msg/Outer"].decode()
    assert text.count("MSG: pkg/Inner") == 1 and text.count("MSG: std_msgs/Header") == 1


def test_a_cyclic_sidecar_terminates():
    module = load_local("catalogRosDb3")
    data = ("MSG: pkg/A\npkg/B b\n" + "=" * 80 + "\nMSG: pkg/B\npkg/A a\n").encode()
    assert module.parse_sidecar(data)["pkg/A"].decode().count("MSG:") == 1


@pytest.mark.parametrize("data", [b"", b"no sections here\n", b"\xff\xfe\x00", b"MSG: onlyone\nint8 x\n",
                                  b"MSG: a/b/c/d\nint8 x\n"])
def test_unusable_sidecars_are_empty(data):
    module = load_local("catalogRosDb3")
    assert not module.parse_sidecar(data)


def test_a_sidecar_over_its_bounds_is_empty():
    module = load_local("catalogRosDb3")
    assert not module.parse_sidecar(b"x" * (module.SIDECAR_BYTES_LIMIT + 1))
    many = "".join("MSG: p/T%d\nint8 x\n" % number for number in range(module.SIDECAR_SECTIONS_LIMIT + 1))
    assert not module.parse_sidecar(many.encode())
    assert len(module.parse_sidecar("".join("MSG: p/T%d\nint8 x\n" % n for n in range(
        module.SIDECAR_SECTIONS_LIMIT)).encode())) == module.SIDECAR_SECTIONS_LIMIT


def test_the_inference_and_the_reader_name_the_sidecar_the_same():
    assert load_local("catalogInference").DB3_SIDECAR_NAME == load_local("catalogRosDb3").SIDECAR_NAME == SIDECAR_NAME


# -- the sidecar in inference ----------------------------------------------------------------------------------------

def infer(files):
    asset = FakeAsset()
    for key, data in files.items():
        asset.put(key, data)
    return asset, asset.infer()


def test_a_sidecar_defines_a_type_the_bag_and_the_shipped_set_do_not():
    bag = db3_bytes(standard_recording() + CUSTOM)
    _, without = infer({"/bag/a_0.db3": bag})
    assert columns(by_topic(without)["/custom"]) == ["payload_bytes"]
    asset, with_sidecar = infer({"/bag/a_0.db3": bag, "/bag/" + SIDECAR_NAME: SIDECAR})
    assert columns(by_topic(with_sidecar)["/custom"]) == ["value", "inner", "payload_bytes"]
    assert asset.object_calls == [("/bag/" + SIDECAR_NAME, load_local("catalogRosDb3").SIDECAR_BYTES_LIMIT + 1)]
    assert with_sidecar.skipped == []


def test_the_order_is_in_file_then_sidecar_then_shipped():
    recording = [("/chatter", "std_msgs/msg/String", [(1, string_cdr("x"))])]
    sidecar = b"MSG: std_msgs/String\nstring side\n"
    shipped = by_topic(infer({"/b/a.db3": db3_bytes(recording, schema_version=3)})[1])
    assert columns(shipped["/chatter"]) == ["data", "payload_bytes"]
    beside = by_topic(infer({"/b/a.db3": db3_bytes(recording, schema_version=3), "/b/" + SIDECAR_NAME: sidecar})[1])
    assert columns(beside["/chatter"]) == ["side", "payload_bytes"]
    in_file = db3_bytes(recording, definitions={"std_msgs/msg/String": ("ros2msg", "string own\n")})
    both = by_topic(infer({"/b/a.db3": in_file, "/b/" + SIDECAR_NAME: sidecar})[1])
    assert columns(both["/chatter"]) == ["own", "payload_bytes"]


def test_a_sidecar_in_another_folder_does_not_apply():
    bag = db3_bytes(standard_recording() + CUSTOM)
    asset, result = infer({"/bag/a_0.db3": bag, "/other/" + SIDECAR_NAME: SIDECAR})
    assert columns(by_topic(result)["/custom"]) == ["payload_bytes"] and asset.object_calls == []


def test_an_oversized_sidecar_is_not_read_and_a_bad_one_is_ignored():
    module = load_local("catalogRosDb3")
    bag = db3_bytes(standard_recording() + CUSTOM)
    asset, result = infer({"/bag/a_0.db3": bag, "/bag/" + SIDECAR_NAME: b"x" * (module.SIDECAR_BYTES_LIMIT + 1)})
    assert asset.object_calls == [] and columns(by_topic(result)["/custom"]) == ["payload_bytes"]
    _, result = infer({"/bag/a_0.db3": bag, "/bag/" + SIDECAR_NAME: b"\xff\xfe garbage"})
    assert columns(by_topic(result)["/custom"]) == ["payload_bytes"] and result.skipped == []


def test_a_failed_sidecar_read_fails_the_run():
    module = load_local("catalogInference")
    asset = FakeAsset()
    asset.put("/b/a_0.db3", db3_bytes()).put("/b/" + SIDECAR_NAME, SIDECAR)

    def failing(listed, limit):
        raise ConnectionResetError("reset")
    with pytest.raises(module.InferenceReadError):
        module.infer_schema(asset.files, asset.read_range, failing)


def test_a_sidecar_is_not_a_table_and_does_not_hide_the_folder():
    _, result = infer({"/bag/a_0.db3": db3_bytes(), "/bag/" + SIDECAR_NAME: SIDECAR})
    assert SIDECAR_NAME not in "".join(entry for table in result.document["tables"] for entry in table["match"])


# -- file-compressed bags in inference --------------------------------------------------------------------------------

def test_the_double_extension_is_a_db3_kind_with_its_own_glob():
    module = load_local("catalogInference")
    assert module._kind("/b/a.db3.zstd") == module._kind("/b/a.DB3.ZSTD") == "db3"
    assert module._kind("/b/a.zstd") is None and module._kind("/b/.db3.zstd") is None
    plain = db3_bytes()
    _, result = infer({"/b/a_0.db3.zstd": compress(plain)})
    assert result.document["tables"][0]["match"] == ["b/*.db3.zstd"]
    _, mixed = infer({"/b/a_0.db3.zstd": compress(plain), "/b/b_0.db3": plain})
    assert mixed.document["tables"][0]["match"] == ["b/*.db3", "b/*.db3.zstd"]


def test_a_compressed_bag_gives_the_tables_of_the_plain_one():
    plain = db3_bytes()
    _, first = infer({"/b/a.db3": plain})
    _, second = infer({"/b/a.db3.zstd": compress(plain)})
    first_tables = [dict(table, match=None) for table in first.document["tables"]]
    second_tables = [dict(table, match=None) for table in second.document["tables"]]
    assert first_tables == second_tables and second.skipped == []


def test_a_compressed_bag_is_read_by_ranges_and_leaves_no_temporary_file(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    asset, result = infer({"/b/a.db3.zstd": compress(db3_bytes())})
    assert len(result.document["tables"]) == 3 and asset.object_calls == [] and os.listdir(tmp_path) == []


def test_only_a_few_compressed_bags_per_folder_are_read():
    module = load_local("catalogInference")
    plain = compress(db3_bytes())
    asset, result = infer({"/b/f%d.db3.zstd" % number: plain for number in range(module.DB3_ZSTD_FILES_LIMIT + 4)})
    assert len({key for key, _, _ in asset.range_calls}) == module.DB3_ZSTD_FILES_LIMIT
    assert len(result.document["tables"]) == 3 and result.skipped == []


def test_a_message_compressed_bag_inside_a_file_compressed_one_reads():
    _, result = infer({"/b/a.db3.zstd": compress(db3_bytes(compress=True))})
    assert len(result.document["tables"]) == 3


def test_damaged_compressed_bags_are_skipped_with_a_reason(tmp_path):
    plain = db3_bytes()
    good = compress(plain)
    cases = {
        "/b/trunc.db3.zstd": (good[:len(good) // 2], {"truncatedContainer"}),
        "/b/empty.db3.zstd": (b"", {"emptyFile"}),
        "/b/notzstd.db3.zstd": (b"PK\x03\x04" + b"\x00" * 50, {"unreadableFile"}),
        "/b/garbage.db3.zstd": (b"\x28\xb5\x2f\xfd" + b"\xff" * 64, {"unreadableFile"}),
        "/b/inner.db3.zstd": (compress(b"not sqlite" * 50), {"unreadableFile"}),
    }
    for key, (data, reasons) in cases.items():
        _, result = infer({key: data})
        assert [entry["reason"] for entry in result.skipped] and result.skipped[0]["reason"] in reasons, key
        assert result.document["tables"] == []


def test_a_decompression_bomb_is_refused_by_its_declared_size_before_any_output(monkeypatch, tmp_path):
    module = load_local("catalogInference")
    monkeypatch.setattr(module, "DB3_ZSTD_OUTPUT_LIMIT", 1 << 20)
    bomb = compress(b"\x00" * (4 << 20))
    assert len(bomb) < 1000
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    asset, result = infer({"/b/a.db3.zstd": bomb})
    assert result.skipped == [{"relativeFileKey": "/b/a.db3.zstd", "reason": "unreadableFile"}]
    assert os.listdir(tmp_path) == []


def test_a_decompression_bomb_of_unknown_size_is_cut_at_the_bound_while_writing(monkeypatch, tmp_path):
    module = load_local("catalogInference")
    monkeypatch.setattr(module, "DB3_ZSTD_OUTPUT_LIMIT", 1 << 20)
    compressor = zstandard.ZstdCompressor(write_content_size=False)
    sink = io.BytesIO()
    with compressor.stream_writer(sink, closefd=False) as writer:
        for _ in range(64):
            writer.write(b"\x00" * (1 << 20))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    _, result = infer({"/b/a.db3.zstd": sink.getvalue()})
    assert result.skipped == [{"relativeFileKey": "/b/a.db3.zstd", "reason": "unreadableFile"}]
    assert os.listdir(tmp_path) == []


def test_a_frame_that_asks_for_a_huge_window_is_refused():
    sqlite = load_local("catalogSqlite")
    rosbag = load_local("catalogRosDb3")
    parameters = zstandard.ZstdCompressionParameters.from_level(3, window_log=30, write_content_size=False)
    sink = io.BytesIO()
    with zstandard.ZstdCompressor(compression_params=parameters).stream_writer(sink, closefd=False) as writer:
        writer.write(b"abc" * 100)
    with pytest.raises(sqlite.SqliteLimit):
        rosbag.zstd_to_file(io.BytesIO(sink.getvalue()), os.path.join(tempfile.mkdtemp(), "x"), 1 << 30)


def test_the_stream_reader_stays_inside_the_declared_output_when_the_frame_lies(tmp_path):
    rosbag = load_local("catalogRosDb3")
    sqlite = load_local("catalogSqlite")
    target = str(tmp_path / "out")
    data = compress(b"a" * 5000)
    assert rosbag.zstd_to_file(io.BytesIO(data), target, 5000) == 5000
    with pytest.raises(sqlite.SqliteLimit):
        rosbag.zstd_to_file(io.BytesIO(data), target, 4999)
    with pytest.raises(sqlite.SqliteUnreadable):
        rosbag.zstd_to_file(io.BytesIO(b"\x00\x01\x02\x03\x04\x05\x06"), target, 4999)
    with pytest.raises(sqlite.SqliteUnreadable):
        rosbag.zstd_to_file(io.BytesIO(b""), target, 4999)


def test_the_guard_runs_for_each_chunk_while_writing(tmp_path):
    rosbag = load_local("catalogRosDb3")
    calls = []
    noise = os.urandom(3 << 20)
    rosbag.zstd_to_file(io.BytesIO(compress(noise)), str(tmp_path / "o"), 1 << 30, lambda: calls.append(1))
    assert len(calls) >= 3

    class Stop(Exception):
        pass

    def stop():
        raise Stop()
    with pytest.raises(Stop):
        rosbag.zstd_to_file(io.BytesIO(compress(os.urandom(2 << 20))), str(tmp_path / "p"), 1 << 30, stop)


# -- extraction (moto) --------------------------------------------------------------------------------------------------

@pytest.fixture()
def world(monkeypatch, tmp_path):
    aws_environment(monkeypatch)
    with mock_aws():
        yield ExtractWorld(tmp_path)


def run(world, key, data, sidecar=None, limits=None):
    version = world.put(key, data)
    files = {key: data}
    if sidecar is not None:
        world.put(key.rsplit("/", 1)[0] + "/" + SIDECAR_NAME, sidecar)
        files[key.rsplit("/", 1)[0] + "/" + SIDECAR_NAME] = sidecar
    asset = FakeAsset()
    for name, body in files.items():
        asset.put(name, body)
    document = asset.infer().document
    names = [table["name"] for table in document["tables"]]
    result = world.extract_one(world.item(key, version, tables=names), document, limits=limits)
    rows = {}
    source = world.keys.source_key(key)
    dropped = ("relative_key", "version_id")
    for table in document["tables"]:
        parts = [part for part in world.part_keys(table["name"]) if "part-%s-" % source in part]
        rows[table["topics"][0]] = sorted(
            ({k: v for k, v in row.items() if k not in dropped}
             for part in parts for row in world.read_part(part).read().to_pylist()),
            key=lambda row: (row["log_time_ns"], row["sequence"]))
    return result, rows


def test_a_sidecar_defined_type_extracts_decoded_values(world):
    bag = db3_bytes(standard_recording() + CUSTOM)
    result, rows = run(world, "/bag/a_0.db3", bag, SIDECAR)
    assert result["status"] == "ok"
    assert [row["value"] for row in rows["/custom"]] == [7, 8]
    assert [row["inner"]["label"] for row in rows["/custom"]] == ["z", "y"]


def test_a_missing_sidecar_leaves_the_type_envelope_only(world):
    result, rows = run(world, "/bag/a_0.db3", db3_bytes(standard_recording() + CUSTOM))
    assert result["status"] == "ok" and set(rows["/custom"][0]) >= {"payload_bytes"} and "value" not in rows["/custom"][0]


def test_an_oversized_sidecar_is_ignored_at_extraction(world):
    module = load_local("catalogRosDb3")
    bag = db3_bytes(standard_recording() + CUSTOM)
    version = world.put("/bag/a_0.db3", bag)
    world.put("/bag/" + SIDECAR_NAME, b"x" * (module.SIDECAR_BYTES_LIMIT + 1))
    document = FakeAsset().put("/bag/a_0.db3", bag).infer().document
    result = world.extract_one(world.item("/bag/a_0.db3", version, tables=[t["name"] for t in document["tables"]]),
                               document)
    assert result["status"] == "ok"


def test_a_compressed_bag_extracts_the_rows_of_the_plain_one(world):
    plain = db3_bytes()
    _, expected = run(world, "/bag/a_0.db3", plain)
    result, rows = run(world, "/bag/a_0.db3.zstd", compress(plain))
    assert result["status"] == "ok" and rows == {topic: [dict(row) for row in values]
                                                  for topic, values in expected.items()}
    index = result["fileIndexRow"]
    assert index["extension"] == ".db3.zstd" and index["format"] == "db3" and index["message_count"] == 9


def test_a_compressed_bag_equals_the_mcap_of_the_recording(world):
    result, rows = run(world, "/bag/a_0.db3.zstd", compress(db3_bytes()))
    _, mcap_rows = run(world, "/bag/a.mcap", mcap_of())
    assert rows == mcap_rows


def test_the_compressed_file_is_removed_before_the_rows_are_read(world, tmp_path):
    result, _ = run(world, "/bag/a_0.db3.zstd", compress(db3_bytes()))
    leftovers = [name for directory in tmp_path.iterdir() if directory.is_dir() for name in os.listdir(directory)]
    assert "source" not in leftovers and result["status"] == "ok"


def test_the_decompressed_size_is_bounded_by_the_file_limit_less_the_compressed_size(world):
    extract = load_local("catalogExtract")
    plain = db3_bytes()
    data = compress(plain)
    limits = extract.Limits(max_file_bytes=len(data) + len(plain) // 2)
    result, rows = run(world, "/bag/a_0.db3.zstd", data, limits=limits)
    assert result["status"] == "skipped" and result["reason"] == "extractLimitExceeded" and not any(rows.values())
    ok = extract.Limits(max_file_bytes=len(data) + len(plain) + 10)
    result, _ = run(world, "/bag/b_0.db3.zstd", data, limits=ok)
    assert result["status"] == "ok"


def test_a_bomb_is_refused_before_and_while_it_decompresses(world):
    extract = load_local("catalogExtract")
    bomb = compress(b"\x00" * (8 << 20))
    result, _ = _skip_item(world, "/bag/a_0.db3.zstd", bomb, extract.Limits(max_file_bytes=1 << 20))
    assert result["status"] == "skipped" and result["reason"] == "extractLimitExceeded"
    sink = io.BytesIO()
    with zstandard.ZstdCompressor(write_content_size=False).stream_writer(sink, closefd=False) as writer:
        for _ in range(8):
            writer.write(b"\x00" * (1 << 20))
    result, _ = _skip_item(world, "/bag/b_0.db3.zstd", sink.getvalue(), extract.Limits(max_file_bytes=1 << 20))
    assert result["status"] == "skipped" and result["reason"] == "extractLimitExceeded"


def _skip_item(world, key, data, limits):
    version = world.put(key, data)
    document = FakeAsset().put(key, compress(db3_bytes())).infer().document
    names = [table["name"] for table in document["tables"]]
    result = world.extract_one(world.item(key, version, tables=names), document, limits=limits)
    return result, document


@pytest.mark.parametrize("make,reason", [
    (lambda good: good[:len(good) // 2], {"truncatedContainer"}),
    (lambda good: b"\x28\xb5\x2f\xfd" + b"\xff" * 80, {"unreadableFile"}),
    (lambda good: b"PK\x03\x04" + b"\x00" * 80, {"unreadableFile"}),
    (lambda good: compress(b"plain text, not a database" * 100), {"unreadableFile"}),
])
def test_damaged_compressed_bags_are_skipped_and_still_get_a_file_index_row(world, make, reason):
    good = compress(db3_bytes())
    result, _ = _skip_item(world, "/bag/a_0.db3.zstd", make(good), None or load_local("catalogExtract").LAMBDA_LIMITS)
    assert result["status"] == "skipped" and result["reason"] in reason
    assert result["fileIndexRow"]["format"] == "db3" and result["fileIndexRow"]["extension"] == ".db3.zstd"


def test_the_extractor_names_the_double_extension():
    extract = load_local("catalogExtract")
    assert extract.file_format("/a/b_0.db3.zstd") == (".db3.zstd", "db3")
    assert extract.file_format("/a/b_0.DB3.ZSTD") == (".db3.zstd", "db3")
    assert extract.file_format("/a/.db3.zstd")[1] == "other"
    assert extract.file_format("/a/x.zstd") == (".zstd", "other")
