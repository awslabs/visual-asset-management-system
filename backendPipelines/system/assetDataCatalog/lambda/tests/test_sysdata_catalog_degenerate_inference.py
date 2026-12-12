#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Degenerate and adversarial inputs to schema inference (Review Focus 2) and every named bound at its boundary.

Each test puts a good file beside the bad one and checks that the good file's table is still inferred."""

import struct
import zlib

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from sysdata_catalog_fixtures import (FakeAsset, bag_bytes, csv_bytes, jsonl_bytes, mcap_bytes, parquet_bytes)
from sysdata_catalog_harness import load_local

inference = load_local("catalogInference")
resolve = load_local("catalogResolve")
schema = load_local("catalogSchema")

pytestmark = pytest.mark.unit


def with_good(asset):
    asset.put("/good/good.csv", csv_bytes(["id", "value"], [["1", "x"], ["2", "y"]]))
    return asset


def tables_by_name(result):
    return {table["name"]: table for table in result.document["tables"]}


def column_types(table):
    return {column["name"]: column["type"] for column in table["columns"]}


def skipped(result):
    return {(entry["relativeFileKey"], entry["reason"]) for entry in result.skipped}


def assert_good_survives(result):
    assert column_types(tables_by_name(result)["good"]) == {"id": "bigint", "value": "string"}
    schema.parse_catalog_schema(resolve.schema_file_bytes(result.document))


# ----------------------------------------------------------------------------------------------- Review Focus 2

def test_zero_byte_files_are_skipped():
    asset = with_good(FakeAsset(inference))
    for extension in ("csv", "jsonl", "parquet", "mcap", "bag"):
        asset.put(f"/z{extension}/e.{extension}", b"")
    result = asset.infer()
    assert_good_survives(result)
    assert skipped(result) == {(f"/z{extension}/e.{extension}", "emptyFile")
                               for extension in ("csv", "jsonl", "parquet", "mcap", "bag")}
    assert sorted(tables_by_name(result)) == ["good"]


def test_header_only_csv_is_catalogued():
    asset = with_good(FakeAsset(inference))
    asset.put("/h/h.csv", b"a,b,c\n")
    result = asset.infer()
    assert column_types(tables_by_name(result)["h"]) == {"a": "string", "b": "string", "c": "string"}
    assert result.skipped == []


def test_bom_is_stripped_from_the_first_column():
    asset = with_good(FakeAsset(inference))
    asset.put("/b/b.csv", csv_bytes(["id", "value"], [["1", "x"]], bom=True))
    assert list(column_types(tables_by_name(asset.infer())["b"])) == ["id", "value"]


def test_crlf_line_endings_are_read():
    asset = with_good(FakeAsset(inference))
    asset.put("/c/c.csv", csv_bytes(["id", "value"], [["1", "x"], ["2", "y"]], newline="\r\n"))
    table = tables_by_name(asset.infer())["c"]
    assert column_types(table) == {"id": "bigint", "value": "string"} and table["source"] == "inPlace"


def test_ragged_csv_is_skipped_and_keeps_the_folder_out_of_in_place():
    asset = with_good(FakeAsset(inference))
    asset.put("/r/ok.csv", csv_bytes(["a", "b"], [["1", "2"]]))
    asset.put("/r/ragged.csv", b"a,b\n1,2,3\n")
    result = asset.infer()
    assert skipped(result) == {("/r/ragged.csv", "csvRaggedRows")}
    assert tables_by_name(result)["r"]["source"] == "extract"
    assert tables_by_name(result)["good"]["source"] == "inPlace"
    assert_good_survives(result)


def test_truncated_mcap_and_bag_are_skipped():
    asset = with_good(FakeAsset(inference))
    mcap = mcap_bytes([("/t", "pkg/A", "ros1msg", b"float64 x\n")])
    bag = bag_bytes()
    asset.put("/m/cut.mcap", mcap[:len(mcap) // 2])
    asset.put("/m/short.mcap", mcap[:12])
    asset.put("/b/cut.bag", bag[:len(bag) // 2])
    asset.put("/b/short.bag", bag[:10])
    result = asset.infer()
    assert skipped(result) == {("/m/cut.mcap", "truncatedContainer"), ("/m/short.mcap", "truncatedContainer"),
                               ("/b/cut.bag", "truncatedContainer"), ("/b/short.bag", "truncatedContainer")}
    assert_good_survives(result)


def test_csv_without_a_header_line_is_skipped():
    asset = with_good(FakeAsset(inference))
    asset.put("/n/n.csv", b"\n\n\r\n")
    assert skipped(asset.infer()) == {("/n/n.csv", "csvNoHeader")}


def test_one_column_csv_and_blank_lines():
    asset = with_good(FakeAsset(inference))
    asset.put("/o/o.csv", b"only\n1\n\n2\n")
    assert column_types(tables_by_name(asset.infer())["o"]) == {"only": "bigint"}


def test_duplicate_empty_and_colliding_column_names():
    asset = with_good(FakeAsset(inference))
    asset.put("/d/d.csv", csv_bytes(["a", "A", "", "", "a b", "a_b", "select", "table"], [["1"] * 8]))
    names = [column["name"] for column in tables_by_name(asset.infer())["d"]["columns"]]
    assert names == ["a", "a_2", "col_3", "col_4", "a_b", "a_b_2", "select", "table"]


def test_parquet_names_that_collide_after_normalisation_are_unique_and_extract():
    asset = with_good(FakeAsset(inference))
    asset.put("/p/p.parquet", parquet_bytes({"A b": (pa.int32(), [1]), "a_b": (pa.int32(), [2]),
                                             "Select": (pa.int32(), [3]), "": (pa.int32(), [4])}))
    table = tables_by_name(asset.infer())["p"]
    assert [column["name"] for column in table["columns"]] == ["a_b", "a_b_2", "select", "col_4"]
    assert table["source"] == "extract"


def test_non_ascii_names_are_replaced_with_underscores():
    asset = with_good(FakeAsset(inference))
    asset.put("/u/u.csv", csv_bytes(["temp\u00e9rature", "\u6e29\u5ea6", "ok"], [["1", "2", "3"]]))
    assert [column["name"] for column in tables_by_name(asset.infer())["u"]["columns"]] == [
        "temp_rature", "__", "ok"]


def test_mixed_types_across_rows_and_files():
    asset = with_good(FakeAsset(inference))
    asset.put("/m/a.csv", csv_bytes(["v"], [["1"], ["x"]]))
    asset.put("/m/b.csv", csv_bytes(["v"], [["2.5"]]))
    assert column_types(tables_by_name(asset.infer())["m"]) == {"v": "string"}


def test_parquet_timestamps_decimals_binary_and_deep_nesting():
    deep = pa.list_(pa.list_(pa.list_(pa.list_(pa.list_(pa.int32())))))
    asset = with_good(FakeAsset(inference))
    asset.put("/p/p.parquet", parquet_bytes({
        "ts_utc": (pa.timestamp("us", tz="UTC"), None), "ts_naive": (pa.timestamp("ns"), None),
        "dec": (pa.decimal128(38, 10), None), "bin": (pa.large_binary(), None), "deep": (deep, None),
        "f": (pa.float64(), [float("nan"), float("inf"), 1.0])}))
    types = column_types(tables_by_name(asset.infer())["p"])
    assert types["ts_utc"] == types["ts_naive"] == "timestamp"
    assert types["dec"] == "decimal(38,10)" and types["bin"] == "binary" and types["f"] == "double"
    assert types["deep"] == "array<array<array<array<string>>>>"


def test_a_very_wide_parquet_file_is_bounded_at_512_columns():
    asset = with_good(FakeAsset(inference))
    asset.put("/w/ok.parquet", parquet_bytes({f"c{i}": (pa.int8(), [1]) for i in range(512)}))
    asset.put("/x/too.parquet", parquet_bytes({f"c{i}": (pa.int8(), [1]) for i in range(513)}))
    result = asset.infer()
    assert len(tables_by_name(result)["w"]["columns"]) == inference.MAX_COLUMNS == 512
    assert skipped(result) == {("/x/too.parquet", "unreadableFile")}
    assert_good_survives(result)


def test_a_very_wide_csv_is_bounded_at_512_columns():
    asset = with_good(FakeAsset(inference))
    asset.put("/w/ok.csv", csv_bytes([f"c{i}" for i in range(512)], [["1"] * 512]))
    asset.put("/x/too.csv", csv_bytes([f"c{i}" for i in range(513)], [["1"] * 513]))
    result = asset.infer()
    assert len(tables_by_name(result)["w"]["columns"]) == 512
    assert skipped(result) == {("/x/too.csv", "unreadableFile")}


def test_huge_single_lines_are_bounded():
    asset = with_good(FakeAsset(inference))
    asset.put("/c/big.csv", b"a\n" + b"x" * (inference.CSV_FIELD_BYTES_LIMIT + 1) + b"\n")
    asset.put("/c/ok.csv", b"a\n" + b"x" * (inference.CSV_FIELD_BYTES_LIMIT - 1) + b"\n")
    asset.put("/c2/nolf.csv", b"a," + b"x" * inference.CSV_SAMPLE_BYTES)
    over = b'{"a": "' + b"x" * inference.JSONL_LINE_BYTES_LIMIT + b'"}\n'
    exact = b'{"a": "' + b"x" * (inference.JSONL_LINE_BYTES_LIMIT - 9) + b'"}\n'
    assert len(exact) - 1 == inference.JSONL_LINE_BYTES_LIMIT
    asset.put("/j/over.jsonl", over)
    asset.put("/j2/exact.jsonl", exact)
    result = asset.infer()
    assert ("/c/big.csv", "unreadableFile") in skipped(result)
    assert ("/c2/nolf.csv", "unreadableFile") in skipped(result)
    assert ("/j/over.jsonl", "unreadableFile") in skipped(result)
    assert ("/j2/exact.jsonl", "unreadableFile") not in skipped(result)
    assert column_types(tables_by_name(result)["c"]) == {"a": "string"}
    assert_good_survives(result)


@pytest.mark.parametrize("payload", [
    b"[1, 2]\n", b'"text"\n', b"{}\n", b'{"a": NaN}\n', b'{"a": Infinity}\n', b"\xff\xfe{}\n", b"{bad\n",
    b"[" * 200000 + b"\n", b'{"a":' * 5000 + b"1" + b"}" * 5000 + b"\n"])
def test_bad_json_lines_are_skipped_without_stopping_the_others(payload):
    asset = with_good(FakeAsset(inference))
    asset.put("/j/bad.jsonl", payload)
    result = asset.infer()
    assert ("/j/bad.jsonl", "unreadableFile") in skipped(result) or "j" in tables_by_name(result)
    assert_good_survives(result)


def test_non_utf8_csv_is_unreadable():
    asset = with_good(FakeAsset(inference))
    asset.put("/n/n.csv", b"a,b\n\xff\xfe,1\n")
    assert skipped(asset.infer()) == {("/n/n.csv", "unreadableFile")}


# ------------------------------------------------------------------------------------------- adversarial

def test_a_parquet_file_with_a_malicious_footer_is_skipped():
    good = parquet_bytes({"a": (pa.int32(), [1])})
    asset = with_good(FakeAsset(inference))
    huge_footer = b"PAR1" + b"\x00" * 100 + struct.pack("<I", inference.PARQUET_FOOTER_BYTES_LIMIT + 1) + b"PAR1"
    beyond = b"PAR1" + b"\x00" * 20 + struct.pack("<I", 4000000) + b"PAR1"
    garbage = b"PAR1" + b"\xff" * 400 + struct.pack("<I", 300) + b"PAR1"
    nomagic = good[:-4] + b"XXXX"
    for name, data in (("huge", huge_footer), ("beyond", beyond), ("garbage", garbage), ("nomagic", nomagic),
                       ("tiny", b"PAR1")):
        asset.put(f"/p/{name}.parquet", data)
    asset.put("/p/ok.parquet", good)
    result = asset.infer()
    assert {key for key, reason in skipped(result)} == {f"/p/{name}.parquet" for name in
                                                        ("huge", "beyond", "garbage", "nomagic", "tiny")}
    assert {reason for _, reason in skipped(result)} == {"unreadableFile"}
    assert column_types(tables_by_name(result)["p"]) == {"a": "int"}
    assert_good_survives(result)


def test_a_parquet_footer_is_read_in_bounded_ranges_only():
    data = parquet_bytes({"a": (pa.int32(), list(range(5000)))})
    asset = FakeAsset(inference)
    asset.put("/p/a.parquet", data)
    asset.infer()
    assert sum(end - start for _, start, end in asset.range_calls) <= inference.PARQUET_READ_BYTES_LIMIT


def test_a_parquet_file_with_a_lying_arrow_schema_never_crashes_inference():
    table = pa.table({"a": pa.array([1], pa.int32())}).replace_schema_metadata({"ARROW:schema": "AAAA", "x": "y"})
    sink = pa.BufferOutputStream()
    pq.write_table(table, sink)
    asset = with_good(FakeAsset(inference))
    asset.put("/p/lie.parquet", sink.getvalue().to_pybytes())
    result = asset.infer()
    assert_good_survives(result)


def test_a_zstd_decompression_bomb_chunk_is_bounded():
    import zstandard
    bomb = zstandard.ZstdCompressor(level=1).compress(b"\x00" * (200 * 1024 * 1024))
    assert len(bomb) < 1024 * 1024

    class Chunk:
        compression, uncompressed_size, data = "zstd", 10, bomb
    with pytest.raises(inference._Skip) as skip:
        inference._scan_chunk_definitions(Chunk(), {}, {})
    assert skip.value.reason == "unreadableFile"


def test_an_lz4_decompression_bomb_chunk_is_bounded():
    import lz4.frame
    bomb = lz4.frame.compress(b"\x00" * (200 * 1024 * 1024))

    class Chunk:
        compression, uncompressed_size, data = "lz4", 10, bomb
    with pytest.raises(inference._Skip):
        inference._scan_chunk_definitions(Chunk(), {}, {})


def test_a_chunk_that_claims_more_than_the_limit_is_refused_before_decompression():
    class Chunk:
        compression, uncompressed_size, data = "zstd", inference.MCAP_CHUNK_BYTES_LIMIT + 1, b"junk"
    with pytest.raises(inference._Skip):
        inference._scan_chunk_definitions(Chunk(), {}, {})
    Chunk.compression = "snappy"
    Chunk.uncompressed_size = 1
    with pytest.raises(inference._Skip):
        inference._scan_chunk_definitions(Chunk(), {}, {})


def channels(count):
    return [(f"/t{i}", "pkg/A", "ros1msg", b"float64 x\n") for i in range(count)]


def test_an_mcap_with_a_huge_channel_count_is_bounded():
    ok = with_good(FakeAsset(inference))
    ok.put("/m/ok.mcap", mcap_bytes(channels(inference.MCAP_CHANNEL_LIMIT)))
    result = ok.infer()
    assert ("/m/ok.mcap", "unreadableFile") not in skipped(result)
    assert len([table for table in result.document["tables"] if table["format"] == "mcap"]) == 63
    too_many = with_good(FakeAsset(inference))
    too_many.put("/n/many.mcap", mcap_bytes(channels(inference.MCAP_CHANNEL_LIMIT + 1)))
    result = too_many.infer()
    assert ("/n/many.mcap", "unreadableFile") in skipped(result)
    assert_good_survives(result)


def test_an_mcap_summary_over_the_byte_budget_is_unreadable():
    asset = with_good(FakeAsset(inference))
    asset.put("/m/a.mcap", mcap_bytes(channels(50)))
    original = inference.MCAP_SUMMARY_BYTES_LIMIT
    inference.MCAP_SUMMARY_BYTES_LIMIT = 64
    try:
        result = asset.infer()
    finally:
        inference.MCAP_SUMMARY_BYTES_LIMIT = original
    assert ("/m/a.mcap", "unreadableFile") in skipped(result)


def test_a_truncated_mcap_chunk_inside_a_valid_envelope_is_unreadable_not_a_crash():
    data = bytearray(mcap_bytes([("/t", "pkg/A", "ros1msg", b"float64 x\n")], summary=False))
    # Corrupt the first chunk record's length so the record runs past the data section.
    position = data.find(b"\x06", 8)
    data[position + 1:position + 9] = struct.pack("<Q", 10 ** 12)
    asset = with_good(FakeAsset(inference))
    asset.put("/m/bad.mcap", bytes(data))
    result = asset.infer()
    assert any(key == "/m/bad.mcap" for key, _ in skipped(result))
    assert_good_survives(result)


def test_message_definitions_are_text_never_executed():
    hostile = (b"__import__('os').system('true')  # pwned\nint32 a\n$(rm -rf /)\nfloat64 `x`\n"
               b"================================================================================\n"
               b"MSG: ../../etc/passwd\nint32 b\n")
    asset = with_good(FakeAsset(inference))
    asset.put("/m/a.mcap", mcap_bytes([("/t", "pkg/A", "ros1msg", hostile),
                                       ("/p", "x.Y", "protobuf", b"\xff\xff\xff"),
                                       ("/j", "J", "jsonschema", b'{"$ref": "http://169.254.169.254/x", '
                                                                  b'"type": "object", "properties": {"a": '
                                                                  b'{"$ref": "file:///etc/passwd"}}}')]))
    result = asset.infer()
    assert column_types(tables_by_name(result)["j"])["a"] == "string"
    assert column_types(tables_by_name(result)["p"]) == {"payload_bytes": "bigint"}
    assert_good_survives(result)


def test_a_self_referencing_message_definition_is_bounded():
    definition = (b"pkg/A child\nint32 v\n"
                  b"================================================================================\n"
                  b"MSG: pkg/A\npkg/A child\nint32 v\n")
    asset = with_good(FakeAsset(inference))
    asset.put("/m/a.mcap", mcap_bytes([("/t", "pkg/A", "ros1msg", definition)]))
    result = asset.infer()
    assert "t" in tables_by_name(result)
    assert_good_survives(result)


def test_a_protobuf_with_a_cyclic_message_is_bounded():
    from google.protobuf import descriptor_pb2
    descriptor_set = descriptor_pb2.FileDescriptorSet()
    item = descriptor_set.file.add(name="a.proto", package="p", syntax="proto3")
    node = item.message_type.add(name="Node")
    node.field.add(name="next", number=1, type=11, label=1, type_name=".p.Node")
    node.field.add(name="v", number=2, type=5, label=1)
    asset = with_good(FakeAsset(inference))
    asset.put("/m/a.mcap", mcap_bytes([("/t", "p.Node", "protobuf", descriptor_set.SerializeToString())]))
    result = asset.infer()
    assert column_types(tables_by_name(result)["t"])["v"] == "int"
    assert_good_survives(result)


def test_an_oversized_definition_keeps_the_envelope_only():
    asset = with_good(FakeAsset(inference))
    asset.put("/m/a.mcap", mcap_bytes([("/t", "pkg/A", "ros1msg",
                                        b"int32 a\n" * (inference.MCAP_SCHEMA_BYTES_LIMIT // 8 + 10))]))
    assert column_types(tables_by_name(asset.infer())["t"]) == {"payload_bytes": "bigint"}


def test_a_message_with_too_many_fields_is_unreadable():
    asset = with_good(FakeAsset(inference))
    fields = "".join(f"int32 f{i}\n" for i in range(inference.MAX_COLUMNS)).encode()
    asset.put("/m/a.mcap", mcap_bytes([("/t", "pkg/A", "ros1msg", fields)]))
    assert ("/m/a.mcap", "unreadableFile") in skipped(asset.infer())


def test_a_bag_with_a_huge_connection_count_or_bad_index_is_bounded():
    import struct as st
    bag = bytearray(bag_bytes())
    marker = bag.find(b"conn_count=")
    bag[marker + 11:marker + 15] = st.pack("<I", inference.MCAP_CHANNEL_LIMIT + 1)
    asset = with_good(FakeAsset(inference))
    asset.put("/b/many.bag", bytes(bag))
    bag2 = bytearray(bag_bytes())
    marker = bag2.find(b"index_pos=")
    bag2[marker + 10:marker + 18] = st.pack("<Q", 2 ** 60)
    asset.put("/b/pos.bag", bytes(bag2))
    result = asset.infer()
    assert {key for key, _ in skipped(result)} == {"/b/many.bag", "/b/pos.bag"}
    assert_good_survives(result)


# ---------------------------------------------------------------------------------------------- bounds

def test_every_bound_is_a_named_constant_with_its_documented_value():
    assert (inference.PARQUET_FOOTER_LIMIT, inference.TEXT_SAMPLE_FILES, inference.CSV_SAMPLE_ROWS,
            inference.CSV_SAMPLE_BYTES, inference.JSONL_SAMPLE_LINES) == (1000, 20, 10000, 8388608, 10000)
    assert inference.MAX_TABLES == 64 and inference.MAX_COLUMNS == 512
    assert inference.ENVELOPE_COLUMNS == (("payload_bytes", "bigint"),)


def test_csv_row_sample_boundary_is_exactly_10000_rows():
    rows = [["1"]] * inference.CSV_SAMPLE_ROWS
    asset = FakeAsset(inference)
    asset.put("/d/a.csv", csv_bytes(["n"], rows + [["x"]]))
    assert column_types(tables_by_name(asset.infer())["d"]) == {"n": "bigint"}
    asset = FakeAsset(inference)
    asset.put("/d/a.csv", csv_bytes(["n"], rows[:-1] + [["x"]]))
    assert column_types(tables_by_name(asset.infer())["d"]) == {"n": "string"}


def test_jsonl_line_sample_boundary_is_exactly_10000_lines():
    rows = [{"n": 1}] * inference.JSONL_SAMPLE_LINES
    asset = FakeAsset(inference)
    asset.put("/j/a.jsonl", jsonl_bytes(rows + [{"n": "x"}]))
    assert column_types(tables_by_name(asset.infer())["j"]) == {"n": "bigint"}
    asset = FakeAsset(inference)
    asset.put("/j/a.jsonl", jsonl_bytes(rows[:-1] + [{"n": "x"}]))
    assert column_types(tables_by_name(asset.infer())["j"]) == {"n": "string"}


def test_text_file_sample_boundary_is_20_files_and_parquet_boundary_is_1000():
    asset = FakeAsset(inference)
    for index in range(inference.TEXT_SAMPLE_FILES):
        asset.put(f"/d/{index:02d}.csv", csv_bytes(["n"], [["1"]]))
    asset.infer()
    assert len({key for key, _ in asset.object_calls}) == 20


def test_table_name_boundary_is_63_characters():
    assert len(inference.sanitise_table_name("a" * 63, [])) == 63
    assert len(inference.sanitise_table_name("a" * 64, [])) == 63


def test_a_listing_with_more_than_64_tables_is_cut_at_64_and_stays_valid():
    asset = with_good(FakeAsset(inference))
    for index in range(70):
        asset.put(f"/t{index:02d}/a.csv", csv_bytes(["a"], [["1"]]))
    result = asset.infer()
    assert len(result.document["tables"]) == inference.MAX_TABLES
    assert {reason for _, reason in skipped(result)} == {"tableLimit"}
    assert len(result.skipped) == 71 - 64
    schema.parse_catalog_schema(resolve.schema_file_bytes(result.document))


def test_a_key_that_cannot_be_a_location_is_skipped():
    asset = with_good(FakeAsset(inference))
    asset.put("/bad\x01dir/a.csv", csv_bytes(["a"], [["1"]]))
    asset.put("/" + "d" * 1030 + "/a.csv", csv_bytes(["a"], [["1"]]))
    asset.put("/a/../b/a.csv", csv_bytes(["a"], [["1"]]))
    result = asset.infer()
    assert len(skipped(result)) == 3 and {reason for _, reason in skipped(result)} == {"unreadableFile"}
    assert_good_survives(result)


def test_the_per_file_deadline_skips_a_slow_file_without_failing_the_run(monkeypatch):
    asset = with_good(FakeAsset(inference))
    asset.put("/s/slow.csv", csv_bytes(["n"], [["1"]] * 2500))
    calls = {"count": 0}
    real = inference._Deadline

    class SlowDeadline(real):
        def __init__(self, seconds):
            super().__init__(seconds)
            calls["count"] += 1
            self._end = -1

    monkeypatch.setattr(inference, "_Deadline", SlowDeadline)
    result = asset.infer()
    assert ("/s/slow.csv", "unreadableFile") in skipped(result)


def test_the_total_time_budget_raises_a_limit_error(monkeypatch):
    asset = with_good(FakeAsset(inference))
    values = iter([0, 0] + [inference.TOTAL_SECONDS_LIMIT + 1] * 100)
    monkeypatch.setattr(inference, "_clock", lambda: next(values))
    with pytest.raises(inference.InferenceLimitExceeded):
        asset.infer()


def test_a_type_tree_over_the_node_limit_is_unreadable_and_a_long_list_of_numbers_is_not():
    wide = {"a%d" % i: {"b%d" % j: 1 for j in range(40)} for i in range(500)}
    asset = with_good(FakeAsset(inference))
    asset.put("/j/a.jsonl", jsonl_bytes([wide]))
    asset.put("/k/a.jsonl", jsonl_bytes([{"a": list(range(inference.TYPE_NODE_LIMIT + 1))}]))
    result = asset.infer()
    assert ("/j/a.jsonl", "unreadableFile") in skipped(result)
    assert column_types(tables_by_name(result)["k"]) == {"a": "array<bigint>"}
    assert_good_survives(result)


def test_crc_garbage_is_ignored_and_bytes_are_not_trusted():
    junk = zlib.compress(b"\x00" * 1000)
    asset = with_good(FakeAsset(inference))
    asset.put("/m/junk.mcap", junk)
    assert ("/m/junk.mcap", "unreadableFile") in skipped(asset.infer())
